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
from engine.seats import Seats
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


def snapshot_db(desk, *, all_tables=False):
    tables = [r[0] for r in desk.store.read("SELECT name FROM sqlite_master WHERE type='table'"
                                          + ("" if all_tables else " AND name LIKE 'desk_%'"))]
    return {t: [tuple(r) for r in desk.store.read("SELECT * FROM " + t + " ORDER BY rowid")] for t in tables}


def meta_seat(store, *, kind="manager", state="open", sid=SESSION, last_input="input-step-4"):
    """Populate the real Meta schema through its owner; never replace the seat census."""
    from engine.meta import index
    index.ensure(store)
    with store.write("meta") as tx:
        index.put_sessions(tx, [{"id": sid, "backend": "claude", "kind": kind, "state": state,
                                 "created": NOW / 1000 - 3600, "last_input": last_input,
                                 "facts": {"labels": {"kind": kind, "memory_role": kind}}}])
    return index.session(store, sid)


def manager_witness(row):
    from published_source import stable_entry
    return {row["id"]: {"last_input": row["last_input"],
                        "launcher": str(stable_entry("scripts/oc.sh", origin=migrate.__file__))}}


def runtime_desk_seat(store, backend, kind, *, phase="done"):
    """A current runtime card through the real Meta adapter, ownership projection and index writer."""
    import session_card
    from engine.meta import _claude_row, _opencode_row, _own, index, rules
    sid = (SESSION if kind == "desk" else "cc-bbbbbbbb-0000-0000-0000-000000000002"
           ) if backend == "claude" else f"ses_{kind}_census"
    labels = {"kind": kind, "memory_role": kind, "last_input": "desk-input"}
    card = session_card.card(
        id=sid, runtime=backend, lifetime_class="job", labels=labels,
        identity={"role": kind, "agent": "quick-sol61-xhigh"},
        process={"state": "absent" if backend == "claude" else "none", "ready": True},
        turn={"state": "idle"}, episode={"state": "closed", "outcome": "succeeded"},
        work={"coverage": "complete", "running": 0, "pending_inputs": 0,
              "wake": "none", "native_idle": True}, close={"state": "closed"} if backend == "claude" else None,
        store={"kind": "host_claude" if backend == "claude" else "engine", "identity": "census-fixture"})
    if phase == "attention":
        card["episode"]["outcome"] = "failed"
    elif phase == "starting":
        card["process"]["state"] = "starting"
    elif phase == "running":
        card["process"]["state"] = "alive" if backend == "claude" else "none"
        card["turn"]["state"] = "in_progress"
    elif phase == "waiting":
        card["process"]["state"] = "alive" if backend == "claude" else "none"
        card["work"]["pending_inputs"] = 1
    elif phase == "recovering":
        card["work"]["recovery"] = True
    if backend == "claude":
        row = _claude_row({"id": sid, "role": kind, "agent": "quick-sol61-xhigh", "labels": labels,
                           "created": NOW/1000-3600, "last_input_uuid": "desk-input", "archived": False,
                           "card1": card, "record_rowid": 1, "session_rowid": 1, "resident": phase in
                           session_card.LIVE_PHASES})
    else:
        native = {"id": sid, "agent": "quick-sol61-xhigh", "metadata": labels,
                  "time": {"created": NOW-3600000}}
        if phase != "cardless":
            native["card1"] = card
        row = _opencode_row(native, {sid} if phase == "running" else set())
    row = _own(row, rules.RunningOwners([row["facts"]]).owner(sid))
    if phase == "cardless":
        row["facts"].pop("card1", None)
    else:
        assert session_card.phase(row["facts"]["card1"]) == phase
    index.ensure(store)
    with store.write("meta") as tx:
        index.put_sessions(tx, [row])
    return index.session(store, sid)


@pytest.mark.parametrize("backend", ["claude", "opencode"])
@pytest.mark.parametrize("kind", ["desk", "proxy"])
@pytest.mark.parametrize("phase", ["done", "attention", "cardless"])
def test_cutover_finished_runtime_desk_seats_allow_flip(legacy, monkeypatch, backend, kind, phase):
    desk, cfg, _, path = legacy
    row = runtime_desk_seat(desk.store, backend, kind, phase=phase)
    assert row["archived"] == 0 and row["busy"] == 0
    assert row["state"] == ("closed" if backend == "claude" else None if phase == "cardless" else "open")
    run_path = Path(cfg["state_dir"]) / "desk/runs" / RUN / "run.json"
    run = json.loads(run_path.read_text())
    run["desk_session" if kind == "desk" else "proxy_session"] = row["id"]
    write(run_path, run)
    monkeypatch.setattr(migrate, "_unit_census", lambda: [])
    monkeypatch.setattr(migrate, "_proc_census", lambda: [])
    before = snapshot_db(desk, all_tables=True)
    dry = import_legacy(desk.store, cfg, dry_run=True, now_ms=NOW)
    assert dry.preflight["active_seats"] == [] and snapshot_db(desk, all_tables=True) == before
    assert import_legacy(desk.store, cfg, flip=True, now_ms=NOW).phase == "live"
    assert desk.cutover_status() == (1, "live") and not path.exists()


@pytest.mark.parametrize("backend", ["claude", "opencode"])
@pytest.mark.parametrize("run_state", ["finished", "failed", "withdrawn", "none accepted", "abandoned"])
def test_cutover_terminal_runs_prove_cardless_desk_seats_idle(legacy, monkeypatch, backend, run_state):
    from engine.meta import index
    desk, cfg, _, _ = legacy
    rows = [runtime_desk_seat(desk.store, backend, kind) for kind in ("desk", "proxy")]
    for row in rows:
        row["facts"].pop("card1", None)
        row["phase"] = row["state"] = None
    with desk.store.write("meta") as tx:
        index.put_sessions(tx, rows)
    run_path = Path(cfg["state_dir"]) / "desk/runs" / RUN / "run.json"
    run = json.loads(run_path.read_text())
    run.update(state=run_state, session=rows[0]["id"], proxy_session=rows[1]["id"])
    run.pop("desk_session")
    write(run_path, run)
    monkeypatch.setattr(migrate, "_unit_census", lambda: [])
    monkeypatch.setattr(migrate, "_proc_census", lambda: [])
    assert import_legacy(desk.store, cfg, flip=True, now_ms=NOW).phase == "live"


@pytest.mark.parametrize("backend,phase", [
    ("claude", "done"), ("claude", "cardless"), ("opencode", "done"), ("opencode", "attention"),
])
@pytest.mark.parametrize("kind", ["desk", "proxy"])
def test_cutover_idle_desk_seats_need_no_run_when_completion_is_proved(legacy, monkeypatch, backend, phase, kind):
    desk, cfg, _, _ = legacy
    runtime_desk_seat(desk.store, backend, kind, phase=phase)
    (Path(cfg["state_dir"]) / "desk/runs" / RUN / "run.json").unlink()
    monkeypatch.setattr(migrate, "_unit_census", lambda: [])
    monkeypatch.setattr(migrate, "_proc_census", lambda: [])
    assert import_legacy(desk.store, cfg, flip=True, now_ms=NOW).phase == "live"


@pytest.mark.parametrize("backend", ["claude", "opencode"])
@pytest.mark.parametrize("kind", ["desk", "proxy"])
@pytest.mark.parametrize("reason", [
    "busy", "starting", "card starting", "card running", "card waiting", "card recovering",
    "row starting", "row running", "row waiting", "row recovering", "watched",
    "starting run", "running run", "legacy session reference", "additional running run",
    "unreadable run", "nonmapping run", "unproved open", "unproved missing state",
])
def test_cutover_active_runtime_desk_seats_block_without_mutation(legacy, monkeypatch, backend, kind, reason):
    from engine.meta import index
    desk, cfg, _, path = legacy
    row = runtime_desk_seat(desk.store, backend, kind, phase=reason.split()[1] if reason.startswith("card ") else "done")
    run_path = Path(cfg["state_dir"]) / "desk/runs" / RUN / "run.json"
    run = json.loads(run_path.read_text())
    run["desk_session" if kind == "desk" else "proxy_session"] = row["id"]
    if reason == "busy":
        row["busy"] = 1
    elif reason == "starting":
        row["state"] = "starting"
    elif reason.startswith("row "):
        # An OPEN seat keeps evaluating its live row phase even when the card says done (Group 1A invariant 1).
        row["state"] = "open"
        row["phase"] = reason.split()[1]
    elif reason.startswith("card "):
        # Isolate the canonical card phase from the busy column and lifecycle state.
        row["busy"], row["state"], row["phase"] = 0, "closed", None
    elif reason == "watched":
        row["facts"]["watched"] = 1
    elif reason in ("starting run", "running run", "legacy session reference", "additional running run"):
        run["state"] = "starting" if reason == "starting run" else "running"
        if reason == "legacy session reference":
            run["session"] = row["id"]
            run.pop("desk_session", None)
            run.pop("proxy_session", None)
        if reason == "additional running run":
            # A terminal witness in the original run must never outweigh a second live run.
            write(run_path, {**run, "state": "finished"})
            run_path = run_path.parent.parent / "DK-another-run/run.json"
    elif reason.startswith("unproved "):
        row["facts"].pop("card1", None)
        row["phase"] = None
        row["state"] = "open" if reason == "unproved open" else None
        run = {"state": "finished"}  # No terminal witness for this session.
    write(run_path, run)
    if reason == "unreadable run":
        run_path.write_text('{"state": "running",', encoding="utf-8")
    elif reason == "nonmapping run":
        write(run_path, [])
    with desk.store.write("meta") as tx:
        index.put_sessions(tx, [row])
    monkeypatch.setattr(migrate, "_unit_census", lambda: [])
    monkeypatch.setattr(migrate, "_proc_census", lambda: [])
    state, repo = Path(cfg["state_dir"]), Path(cfg["nexus_data"])
    before_db, before_files = snapshot_db(desk, all_tables=True), (snapshot_files(state), snapshot_files(repo))
    head, status = git(repo, "rev-parse", "HEAD"), git(repo, "status", "--porcelain")
    with pytest.raises(CutoverBlocked, match="active_seats"):
        import_legacy(desk.store, cfg, flip=True, now_ms=NOW)
    assert snapshot_db(desk, all_tables=True) == before_db
    assert (snapshot_files(state), snapshot_files(repo)) == before_files
    assert git(repo, "rev-parse", "HEAD") == head and git(repo, "status", "--porcelain") == status and path.exists()


@pytest.mark.parametrize("kind", ["desk", "proxy"])
@pytest.mark.parametrize("reason", ["done", "attention", "gone"])
def test_cutover_group1a_closed_claude_desk_seats_clear_stale_row_phase(legacy, monkeypatch, kind, reason):
    """Group 1A: a finished closed Claude seat whose valid card yields a known non-live phase clears a stale
    live row.phase, and the cutover flips."""
    import session_card
    from engine.meta import index
    desk, cfg, _, path = legacy
    row = runtime_desk_seat(desk.store, "claude", kind, phase="attention" if reason == "attention" else "done")
    if reason == "gone":
        row["facts"]["card1"]["forgotten"] = {"decider": {"kind": "operator"}}
    assert session_card.effective_phase(row["facts"]["card1"]) == reason
    row["state"], row["phase"] = "closed", "waiting"
    with desk.store.write("meta") as tx:
        index.put_sessions(tx, [row])
    run_path = Path(cfg["state_dir"]) / "desk/runs" / RUN / "run.json"
    run = json.loads(run_path.read_text())
    run["desk_session" if kind == "desk" else "proxy_session"] = row["id"]
    write(run_path, run)
    monkeypatch.setattr(migrate, "_unit_census", lambda: [])
    monkeypatch.setattr(migrate, "_proc_census", lambda: [])
    assert migrate._seat_census(desk.store, state=cfg["state_dir"])["active_seats"] == []
    assert import_legacy(desk.store, cfg, flip=True, now_ms=NOW).phase == "live"
    assert desk.cutover_status() == (1, "live") and not path.exists()


@pytest.mark.parametrize("backend", ["claude", "opencode"])
@pytest.mark.parametrize("kind", ["desk", "proxy"])
@pytest.mark.parametrize("reason", [
    "open row waiting", "missing card", "empty card", "card running", "card waiting",
    "busy", "watched", "starting run", "running run",
])
def test_cutover_group1a_fail_closed_boundaries_block_without_mutation(legacy, monkeypatch, backend, kind, reason):
    """Group 1A fail-closed boundaries: only a closed seat with a valid dict card yielding a known non-live
    phase may clear; every other shape still blocks the flip and mutates nothing."""
    from engine.meta import index
    desk, cfg, _, path = legacy
    phase = {"card running": "running", "card waiting": "waiting"}.get(reason, "done")
    row = runtime_desk_seat(desk.store, backend, kind, phase=phase)
    # Force the closed-seat shape the Group 1A guard is about; a live card derives lifecycle "open" above.
    row["state"], row["phase"], row["busy"] = "closed", None, 0
    run_path = Path(cfg["state_dir"]) / "desk/runs" / RUN / "run.json"
    run = json.loads(run_path.read_text())
    run["desk_session" if kind == "desk" else "proxy_session"] = row["id"]
    if reason == "open row waiting":
        row["state"], row["phase"] = "open", "waiting"
    elif reason == "missing card":
        row["facts"], row["phase"] = {}, "waiting"
    elif reason == "empty card":
        row["facts"], row["phase"] = {"card1": {}}, "waiting"
    elif reason == "busy":
        row["busy"] = 1
    elif reason == "watched":
        row["facts"]["watched"] = 1
    elif reason in ("starting run", "running run"):
        run["state"] = "starting" if reason == "starting run" else "running"
    write(run_path, run)
    with desk.store.write("meta") as tx:
        index.put_sessions(tx, [row])
    monkeypatch.setattr(migrate, "_unit_census", lambda: [])
    monkeypatch.setattr(migrate, "_proc_census", lambda: [])
    assert row["id"] in migrate._seat_census(desk.store, state=cfg["state_dir"])["active_seats"]
    state, repo = Path(cfg["state_dir"]), Path(cfg["nexus_data"])
    before_db, before_files = snapshot_db(desk, all_tables=True), (snapshot_files(state), snapshot_files(repo))
    head, status = git(repo, "rev-parse", "HEAD"), git(repo, "status", "--porcelain")
    with pytest.raises(CutoverBlocked, match="active_seats"):
        import_legacy(desk.store, cfg, flip=True, now_ms=NOW)
    assert snapshot_db(desk, all_tables=True) == before_db
    assert (snapshot_files(state), snapshot_files(repo)) == before_files
    assert git(repo, "rev-parse", "HEAD") == head and git(repo, "status", "--porcelain") == status and path.exists()


def runtime_meta_seat(store, backend, cohort, *, archived=False, state=None, traits=None):
    """Use the runtime adapters and ownership projection that actually populate Meta, including pre-stamp Managers."""
    import session_card
    from engine.meta import _claude_row, _opencode_row, _antigravity_row, _own, index, rules
    sid = {"claude": SESSION, "opencode": "ses_manager_census", "antigravity": "agy-manager-census"}[backend]
    kind = {"unstamped": None, "manager": "manager", "manager_fork": "manager_fork",
             "legacy_fork": "fork", "facts_fork": "fork", "ordinary_fork": "fork",
             "unstamped_unplaced": None, "unstamped_role_only": None, "unstamped_agent_only": None,
             "worker": "worker", "helper": "helper", "conductor": "conductor",
             "place_manager": None, "place_fork": None, "place_forklift": None}[cohort]
    manager = cohort == "manager" or cohort.startswith("unstamped")
    labels = {"last_input": "input-step-4", "manager_session": "401"}
    if manager:
        labels.update(lifetime_class="manager", result_required="false")
    if kind is not None:
        labels["kind"] = kind
    if cohort in ("legacy_fork", "ordinary_fork"):
        labels["fork_source"] = "manager" if cohort == "legacy_fork" else "conductor"
    if cohort in ("ordinary_fork", "conductor"):
        labels["program"] = "[ap:OTHER1]"
    labels.update(traits or {})
    host_relationships = {"program": labels.get("program"), "socket": labels.get("socket"),
                          "parent": labels.get("parent_seat")}
    if backend != "opencode" and labels.get("conductor_sid"):
        labels["conductor_id"] = labels["conductor_sid"]
    role = "Manager" if manager and cohort != "unstamped_agent_only" else "conductor" if cohort == "conductor" else "worker"
    agent = None if cohort == "unstamped_role_only" else "manager" if manager else "quick-sol61-xhigh"
    if backend == "claude":
        row = _claude_row({"id": sid, "role": role, "agent": agent, "labels": labels, **host_relationships,
                            "created": NOW/1000-3600, "last_input_uuid": "input-step-4",
                            "archived": archived})
    elif backend == "opencode":
        row = _opencode_row({"id": sid, "agent": agent,
                              "metadata": labels, "time": {"created": NOW-3600000}}, set())
        row["archived"] = int(archived)  # The index's archival column, independent of any lifecycle card.
    else:
        card = session_card.card(
            id=sid, runtime="neon", native_id="native-manager-census", lifetime_class="manager" if manager else "job",
            identity={"role": role, "agent": agent}, labels=labels, process={"state": "absent"},
            turn={"state": "idle"}, episode={"state": "closed", "outcome": "succeeded"},
            work={"coverage": "complete", "running": 0, "pending_inputs": 0, "wake": "none", "native_idle": True},
            close={"state": "closed"}, store={"kind": "host_neon", "identity": "census-fixture"})
        row = _antigravity_row({"id": sid, "role": role, "agent": agent, "labels": labels, **host_relationships,
                               "created": NOW/1000-3600, "last_input_uuid": "input-step-4", "archived": archived,
                               "native_session_id": "native-manager-census", "occupied": False,
                               "card1": card, "version": 1, "card_version": 1, "card_pending": False})
    row = _own(row, rules.RunningOwners([row["facts"]]).owner(sid))
    if cohort.startswith("place_"):
        row["place"] = {"place_manager": "MANAGER", "place_fork": "FORK",
                        "place_forklift": "FORKLIFT"}[cohort]
    elif cohort == "facts_fork":
        row["facts"]["fork_source"] = "manager"
        row["place"] = "UNPLACED"
    elif cohort.startswith("unstamped") and not traits:
        assert row["kind"] is None
        if backend == "antigravity":
            assert not rules.is_manager(row["facts"]) and row["place"] == "QUICK_JOB"
            if cohort == "unstamped_unplaced":
                row["place"] = "UNPLACED"  # An older index may not have projected ownership yet.
        else:
            assert rules.is_manager(row["facts"])
            row["place"] = None  # Prove that stored facts still identify an unprojected old Manager.
    if state is not None:
        row["state"] = state
    index.ensure(store)
    with store.write("meta") as tx:
        index.put_sessions(tx, [row])
    return index.session(store, sid)


@pytest.mark.parametrize("backend,cohort", [
    (backend, cohort) for backend in ("claude", "opencode", "antigravity")
    for cohort in ("manager", "unstamped", "manager_fork", "legacy_fork", "facts_fork",
                   "place_manager", "place_fork", "place_forklift")
] + [("antigravity", cohort) for cohort in ("unstamped_unplaced", "unstamped_role_only", "unstamped_agent_only")])
def test_cutover_runtime_manager_cohorts_require_exact_transition_witness(legacy, monkeypatch, backend, cohort):
    desk, cfg, _, path = legacy
    row = runtime_meta_seat(desk.store, backend, cohort, state="closed")
    monkeypatch.setenv("OPENCODE_SESSION_ID", row["id"])
    monkeypatch.setattr(migrate, "_unit_census", lambda: [])
    monkeypatch.setattr(migrate, "_proc_census", lambda: [])
    state, repo = Path(cfg["state_dir"]), Path(cfg["nexus_data"])
    before = snapshot_db(desk, all_tables=True)
    files, head, status = (snapshot_files(state), snapshot_files(repo)), git(repo, "rev-parse", "HEAD"), git(repo, "status", "--porcelain")
    witness = manager_witness(row)
    stale = deepcopy(witness)
    stale[row["id"]]["last_input"] = "previous-input"
    pinned = deepcopy(witness)
    pinned[row["id"]]["launcher"] = "/fixture/pinned/scripts/oc.sh"
    for transitions in ({}, stale, pinned):
        with pytest.raises(CutoverBlocked, match="manager_seats"):
            import_legacy(desk.store, {**cfg, "desk_manager_transitions": transitions}, flip=True, now_ms=NOW)
        assert snapshot_db(desk, all_tables=True) == before and path.exists()
        assert (snapshot_files(state), snapshot_files(repo)) == files
        assert git(repo, "rev-parse", "HEAD") == head and git(repo, "status", "--porcelain") == status
    dry = import_legacy(desk.store, {**cfg, "desk_manager_transitions": witness}, dry_run=True, now_ms=NOW)
    assert dry.preflight["manager_seats"] == []
    assert dry.preflight["transitioned_managers"] == [row["id"]]
    result = import_legacy(desk.store, {**cfg, "desk_manager_transitions": witness}, flip=True, now_ms=NOW)
    assert result.phase == "live" and not path.exists()


@pytest.mark.parametrize("backend", ["claude", "opencode", "antigravity"])
@pytest.mark.parametrize("kind", ["desk", "manager", "unstamped", "manager_fork"])
def test_cutover_cardless_archived_runtime_rows_never_block(legacy, monkeypatch, backend, kind):
    from engine.meta import index
    desk, cfg, _, _ = legacy
    row = runtime_meta_seat(desk.store, backend, "manager_fork" if kind == "desk" else kind, archived=True)
    if kind == "desk":
        row["kind"] = "desk"
        row["facts"]["metadata"]["kind"] = "desk"
    # Old indexed rows can have no lifecycle card and no lifecycle state at all.
    row["facts"].pop("card1", None)
    row["state"] = None
    with desk.store.write("meta") as tx:
        index.put_sessions(tx, [row])
    persisted = index.session(desk.store, row["id"])
    assert persisted["archived"] == 1 and persisted["state"] is None
    assert migrate._seat_census(desk.store) == {
        "active_seats": [], "manager_seats": [], "transitioned_managers": []}
    monkeypatch.setattr(migrate, "_unit_census", lambda: [])
    monkeypatch.setattr(migrate, "_proc_census", lambda: [])
    assert import_legacy(desk.store, cfg, flip=True, now_ms=NOW).phase == "live"


@pytest.mark.parametrize("backend", ["claude", "opencode", "antigravity"])
@pytest.mark.parametrize("cohort", ["ordinary_fork", "worker", "helper", "conductor"])
def test_cutover_ordinary_program_forks_are_not_manager_seats(legacy, monkeypatch, backend, cohort):
    desk, cfg, _, _ = legacy
    runtime_meta_seat(desk.store, backend, cohort)
    assert migrate._seat_census(desk.store)["manager_seats"] == []
    monkeypatch.setattr(migrate, "_unit_census", lambda: [])
    monkeypatch.setattr(migrate, "_proc_census", lambda: [])
    assert import_legacy(desk.store, cfg, flip=True, now_ms=NOW).phase == "live"


@pytest.mark.parametrize("traits", [
    {"program": "[ap:OTHER1]"}, {"conductor_sid": "agy-conductor"},
    {"socket": "[ap:SOCKET1]", "seat_role": "helper"},
    {"program": "[ap:OTHER1]", "fork_source": "conductor", "forked_from": "agy-conductor"},
])
def test_cutover_neon_nonmanager_traits_override_unstamped_identity(legacy, monkeypatch, traits):
    desk, cfg, _, _ = legacy
    runtime_meta_seat(desk.store, "antigravity", "unstamped", traits=traits)
    assert migrate._seat_census(desk.store)["manager_seats"] == []
    monkeypatch.setattr(migrate, "_unit_census", lambda: [])
    monkeypatch.setattr(migrate, "_proc_census", lambda: [])
    assert import_legacy(desk.store, cfg, flip=True, now_ms=NOW).phase == "live"


@pytest.mark.parametrize("kind,state,key", [
    ("desk", "open", "active_seats"), ("proxy", "open", "active_seats"),
    ("manager", "open", "manager_seats"), ("manager", "closed", "manager_seats"),
])
def test_cutover_real_untransitioned_seats_still_block_flip_without_mutation(
        legacy, monkeypatch, kind, state, key):
    desk, cfg, _, path = legacy
    meta_seat(desk.store, kind=kind, state=state, sid="cc-unproved-census" if kind in ("desk", "proxy") else SESSION)
    monkeypatch.setenv("OPENCODE_SESSION_ID", SESSION)  # The calling Manager gets no blanket exemption.
    monkeypatch.setattr(migrate, "_unit_census", lambda: [])
    monkeypatch.setattr(migrate, "_proc_census", lambda: [])
    before_db, before_files = snapshot_db(desk), snapshot_files(Path(cfg["state_dir"]))
    head = git(Path(cfg["nexus_data"]), "rev-parse", "HEAD")
    with pytest.raises(CutoverBlocked, match=key):
        import_legacy(desk.store, cfg, flip=True, now_ms=NOW)
    assert snapshot_db(desk) == before_db and snapshot_files(Path(cfg["state_dir"])) == before_files
    assert git(Path(cfg["nexus_data"]), "rev-parse", "HEAD") == head and path.exists()


def test_cutover_dry_run_reports_live_manager_pending_and_malformed_without_locks_or_writes(legacy, monkeypatch):
    desk, cfg, p, path = legacy
    meta_seat(desk.store)
    monkeypatch.setenv("OPENCODE_SESSION_ID", SESSION)
    monkeypatch.setattr(migrate, "_unit_census", lambda: ["oc-export.service"])
    monkeypatch.setattr(migrate, "_proc_census", lambda: [{"pid": 42, "script": "oc_desk.py"}])
    monkeypatch.setattr(migrate, "_locks", lambda *args: pytest.fail("Dry run acquired cutover locks."))
    write(Path(cfg["state_dir"]) / "requests/active/001-request-1.json", request(p, outer="pending"))
    (Path(cfg["state_dir"]) / "requests/active/002-malformed.json").write_text("{broken", encoding="utf-8")
    path.with_name("DR-20261202-002.md").write_text("Malformed ruling.\n", encoding="utf-8")
    repo = Path(cfg["nexus_data"])
    git(repo, "add", ".")
    git(repo, "commit", "-m", "Add malformed dry-run fixture")
    before_db, before_files, head = snapshot_db(desk), snapshot_files(Path(cfg["state_dir"])), git(repo, "rev-parse", "HEAD")
    with Store.reader(desk.store.path) as reader:
        result = import_legacy(reader, cfg, dry_run=True, now_ms=NOW)
    assert result.dry_run and (result.imported_rulings, result.import_errors, result.total_md) == (1, 1, 2)
    assert result.preflight["manager_seats"] == [SESSION]
    assert result.preflight["pending_requests"] == ["request-1"]
    assert len(result.preflight["malformed_requests"]) == 1
    assert "002-malformed.json" in result.preflight["malformed_requests"][0]
    assert result.preflight["units"] == ["oc-export.service"]
    assert result.preflight["pids"] == [{"pid": 42, "script": "oc_desk.py"}]
    assert snapshot_db(desk) == before_db and snapshot_files(Path(cfg["state_dir"])) == before_files
    assert git(repo, "rev-parse", "HEAD") == head and path.exists()


@pytest.mark.parametrize("calling_manager", [False, True])
def test_cutover_real_transitioned_manager_allows_dry_run_and_flip(legacy, monkeypatch, calling_manager):
    desk, cfg, _, path = legacy
    row = meta_seat(desk.store)
    if calling_manager:
        monkeypatch.setenv("OPENCODE_SESSION_ID", row["id"])
    cfg = {**cfg, "desk_manager_transitions": manager_witness(row)}
    monkeypatch.setattr(migrate, "_unit_census", lambda: [])
    monkeypatch.setattr(migrate, "_proc_census", lambda: [])
    before_db = snapshot_db(desk)
    dry = import_legacy(desk.store, cfg, dry_run=True, now_ms=NOW)
    assert dry.preflight["manager_seats"] == [] and dry.preflight["transitioned_managers"] == [row["id"]]
    assert snapshot_db(desk) == before_db
    result = import_legacy(desk.store, cfg, flip=True, now_ms=NOW)
    assert result.phase == "live" and desk.cutover_status() == (1, "live") and not path.exists()


@pytest.mark.parametrize("defect", ["missing", "other_session", "stale_input", "pinned_launcher", "malformed"])
def test_cutover_manager_witness_does_not_hide_an_untransitioned_or_resumable_manager(legacy, monkeypatch, defect):
    desk, cfg, _, _ = legacy
    row = meta_seat(desk.store, state="closed")
    witness = manager_witness(row)
    if defect == "missing":
        witness = {}
    elif defect == "other_session":
        witness = {"cc-other-manager": witness[row["id"]]}
    elif defect == "stale_input":
        witness[row["id"]]["last_input"] = "prior-input"
    elif defect == "pinned_launcher":
        witness[row["id"]]["launcher"] = "/var/lib/opencode-companion/runtime/commits/old/scripts/oc.sh"
    else:
        witness[row["id"]] = "Not a transition witness."
    monkeypatch.setattr(migrate, "_unit_census", lambda: [])
    monkeypatch.setattr(migrate, "_proc_census", lambda: [])
    with pytest.raises(CutoverBlocked, match="manager_seats"):
        import_legacy(desk.store, {**cfg, "desk_manager_transitions": witness}, flip=True, now_ms=NOW)


def test_cutover_transitioned_primary_does_not_exempt_other_managers_or_desk_seats(legacy, monkeypatch):
    desk, cfg, _, _ = legacy
    row = meta_seat(desk.store)
    meta_seat(desk.store, sid="cc-standby-manager", state="closed")
    meta_seat(desk.store, sid="cc-live-proxy", kind="proxy")
    cfg = {**cfg, "desk_manager_transitions": manager_witness(row)}
    monkeypatch.setattr(migrate, "_unit_census", lambda: [])
    monkeypatch.setattr(migrate, "_proc_census", lambda: [])
    dry = import_legacy(desk.store, cfg, dry_run=True, now_ms=NOW)
    assert dry.preflight["manager_seats"] == ["cc-standby-manager"]
    assert dry.preflight["active_seats"] == ["cc-live-proxy"]
    with pytest.raises(CutoverBlocked, match="active_seats"):
        import_legacy(desk.store, cfg, flip=True, now_ms=NOW)


def test_cutover_cli_carries_real_manager_transition_witness_to_importer(legacy, monkeypatch, tmp_path):
    import oc_desk
    desk, cfg, _, _ = legacy
    row = meta_seat(desk.store)
    witness_file = tmp_path / "manager-transitions.json"
    write(witness_file, manager_witness(row))
    opened = Store.open
    monkeypatch.setattr(Store, "open", lambda: opened(desk.store.path))
    monkeypatch.setattr(migrate, "_unit_census", lambda: [])
    monkeypatch.setattr(migrate, "_proc_census", lambda: [])
    args = oc_desk.build_parser().parse_args(
        ["import-legacy", "--flip", "--manager-transitions-file", str(witness_file), "--json"])
    assert oc_desk.cmd_import_legacy(args, cfg, caller_details=lambda: {"category": "manager"}) == 0
    assert desk.cutover_status() == (1, "live")


@pytest.mark.parametrize("argv,to,expected", [
    (["--manager", "primary"], None, False),
    (["--desk", "001", "--manager", "primary", "--asks"], None, False),
    (["--manager=primary", "--asks"], None, False),
    (["role:primary", "--asks"], None, False),
    (["--asks"], "role:primary", False),
    (["--manager", "allocator"], None, True),
    (["role:allocator"], None, True),
    (["role:inbox"], None, True),
    (["--manager", "primary"], "role:allocator", True),
    (["--manager", "primary", "role:allocator"], None, True),
    (["--manager", "primary", "--sid", SESSION], None, True),
    (["--manager"], None, True),
    (["--manager", "primary", "--manager", "primary"], None, True),
    (["--manager", 123], None, True),
    (["--manager", "primary", "--unknown-option"], None, True),
    (["--unknown-option"], "role:primary", True),
    ("--manager primary", None, True),
    (None, "role:primary", True),
])
def test_primary_route_exemption_matches_with_and_without_real_seats(argv, to, expected):
    rec = request({"id": "DR-20261202-001", "outcome": "to-manager"})
    rec["delivery"]["argv"] = argv
    if to is not None:
        rec["payload"]["to"] = to
    with Store.memory() as store:
        seats = Seats(store)
        assert is_old_standing_role(rec) is expected
        assert is_old_standing_role(rec, seats=seats) is expected


@pytest.mark.parametrize("manager,outer,receipt,state,expected_legacy,error", [
    ("primary", "delivering", None, "pending", 0, None),
    ("primary", "delivered", {"state": "failed", "output": "No native send."}, "failed", 0, None),
    ("allocator", "delivering", None, "uncertain", 1, "legacy_s10_unbound_standing_role_delivering"),
])
def test_primary_route_full_import_uses_real_seats_before_s10_classification(
        legacy, manager, outer, receipt, state, expected_legacy, error):
    desk, cfg, p, path = legacy
    if manager == "primary":
        p["outcome"] = "to-manager"
        path.write_text(formats.render_ruling(p), encoding="utf-8")
        git(Path(cfg["nexus_data"]), "add", ".")
        git(Path(cfg["nexus_data"]), "commit", "-m", "Seed primary Manager pass-up")
    rec = request(p, outer=outer, receipt=receipt)
    rec["delivery"]["argv"] = ["--manager", manager, "--asks"]
    write(Path(cfg["state_dir"]) / "requests/active/001-request-1.json", rec)
    import_legacy(desk.store, cfg, check_preconditions=False, now_ms=NOW)
    row = desk.store.read("SELECT * FROM desk_deliveries")[0]
    assert (row["state"], row["legacy_imported"], row["last_error"]) == (state, expected_legacy, error)
    assert row["dispatched_message_id"] is None


@pytest.mark.parametrize("in_memory", [False, True])
@pytest.mark.parametrize("has_tenure", [False, True])
@pytest.mark.parametrize("target", ["[ap:PROG99]", "[ap:ALLOC1]", SESSION,
                                    "cc-bbbbbbbb-0000-0000-0000-000000000002",
                                    "ses_direct_migration", "agy-direct-migration"])
@pytest.mark.parametrize("outer", ["delivering", "delivered"])
def test_fresh_store_import_resolves_bare_routes_before_classification(
        legacy, tmp_path, in_memory, has_tenure, target, outer):
    _, cfg, payload, _ = legacy
    path = tmp_path / "desk-migrate.sqlite3"
    store = Store.memory() if in_memory else Store.open(path)
    try:
        if has_tenure:
            Seats(store).hand_over("allocator", to=SESSION, page="[ap:ALLOC1]", tell=False, now=NOW/1000)
        if not in_memory:
            store.close()
            store = Store.open(path)  # Match import_from_path: an empty module-version cache on every invocation.
            assert "seats.tenures" not in store._versions
        before = [tuple(r) for r in store.read("SELECT * FROM engine_schema WHERE name LIKE 'seats.%'")]
        receipt = {"state": "failed", "output": "The send failed without a native dispatch."} if outer == "delivered" else None
        rec = request(payload, outer=outer, receipt=receipt)
        rec["delivery"]["argv"] = [target, "--desk", "001"]
        write(Path(cfg["state_dir"]) / "requests/active/001-request-1.json", rec)
        import_legacy(store, cfg, check_preconditions=False, now_ms=NOW)
        row = dict(store.read("SELECT * FROM desk_deliveries")[0])
        standing = has_tenure and target in ("[ap:ALLOC1]", SESSION)
        expected = "uncertain" if standing else "pending" if outer == "delivering" else "failed"
        assert (row["state"], row["legacy_imported"]) == (expected, int(standing))
        assert row["dispatched_message_id"] is None
        if expected == "failed":
            assert row["retry_count"] == 0 and row["next_retry_at_ms"] == NOW
        assert [tuple(r) for r in store.read("SELECT * FROM engine_schema WHERE name LIKE 'seats.%'")] == before
    finally:
        store.close()


def test_route_resolver_store_errors_propagate_and_close_the_read_only_connection(legacy, tmp_path, monkeypatch):
    from engine.store import StoreError
    _, _, payload, _ = legacy
    path = tmp_path / "desk-route-error.sqlite3"
    with Store.open(path) as seed:
        Seats(seed).hand_over("allocator", to=SESSION, page="[ap:ALLOC1]", tell=False, now=NOW/1000)
    readers = []
    original = Store.reader
    def observe_reader(path):
        reader = original(path)
        readers.append(reader)
        return reader
    monkeypatch.setattr(Store, "reader", observe_reader)
    def broken_resolver(*a, **kw):
        raise StoreError("A real internal resolver failure must not become an uncertain legacy route.")
    monkeypatch.setattr(Seats, "resolve", broken_resolver)
    rec = request(payload, outer="delivering")
    rec["delivery"]["argv"] = ["[ap:PROG99]", "--desk", "001"]
    with Store.open(path) as store:
        with pytest.raises(StoreError, match="internal resolver failure"):
            migrate._resolve_old_routes(store, {"requests": [(None, rec)]})
    assert "_standing_role" not in rec and len(readers) == 1
    with pytest.raises(Exception, match="closed"):
        readers[0].read("SELECT 1")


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
