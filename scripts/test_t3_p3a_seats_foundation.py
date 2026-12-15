"""Upfront immutable acceptance tests for Tail Packet 3 · T3-P3a (AT-T3-06).

LOCKED contract: [ap:MBG56M] rev 4 (§2.1, §2.2, §5.1 P3/P5/P10, §8 T3-P3a, §9 AT-T3-06)
+ Tower clearance [ap:0119JT] non-blocking T3-P3a implementation notes:
  - Note 1 (§2.2 L317): Do NOT patch or import nonexistent rules.manager_session_of; populate
    manager_session in meta_sessions.facts (labels/metadata) and exercise title/Worker:/parent fallbacks.
  - Note 2 (§2.2 L331): meta_sessions.ended_at is None on cleanly closed phase=='done' forks;
    set phase_at / terminal turn end times honestly in settled cohort fixtures.
  - Note 3 (sb_watches mirror checks): Fork doorbells carry body.get("doorbell") is True on
    rule='doorbell', mode='mirror' (distinct from plain engine.switchboard.waiting mirrors where body == {}).
"""
from __future__ import annotations

import importlib
import json
from pathlib import Path
import subprocess
import sys

import pytest

from engine.meta import index as meta_index
from engine.store import Store
from engine.switchboard import watches as sb_watches
from fixtures.w1_fixtures import T0, make_card1, make_meta_store

REPO = Path(__file__).resolve().parent.parent
SCRIPTS = REPO / "scripts"

CC_MGR = "cc-00000000-0000-4000-8000-000000000100"
CC_FORK_1 = "cc-00000000-0000-4000-8000-000000000101"
CC_FORK_2 = "cc-00000000-0000-4000-8000-000000000102"
CC_FORK_3 = "cc-00000000-0000-4000-8000-000000000103"
CC_FORK_SETTLED = "cc-00000000-0000-4000-8000-000000000104"
CC_FORK_CRASHED = "cc-00000000-0000-4000-8000-000000000105"
CC_FORK_GONE = "cc-00000000-0000-4000-8000-000000000106"
CC_FORK_RUNNING = "cc-00000000-0000-4000-8000-000000000107"
SES_FORK = "ses_111111111111111111111111"
AGY_FORK = "agy-00000000-0000-4000-8000-000000000108"


def _seed_fork_session(
    store: Store,
    sid: str,
    *,
    phase: str = "done",
    manager_session: str | None = "Manager-Session-397",
    forked_from: str | None = CC_MGR,
    title: str = "🍴 Fork · Manager-Session-397",
    forklift: bool = False,
    fork_mode: str = "background",
    receipt_ap: str | None = "[ap:RCPT01]",
    created: float = T0 - 600,
    phase_at: float = T0 - 120,
    ended_at: float | None = None,
    outcome: str | None = None,
) -> None:
    """Insert a realistic meta_sessions row for a Manager fork honoring [ap:0119JT] Notes 1 & 2."""
    backend = "claude" if sid.startswith("cc-") else ("antigravity" if sid.startswith("agy-") else "opencode")
    labels: dict = {
        "kind": "manager_fork",
        "fork_source": "manager",
        "fork_mode": fork_mode,
    }
    if manager_session is not None:
        labels["manager_session"] = manager_session
    if forked_from is not None:
        labels["forked_from"] = forked_from
    if forklift:
        labels["forklift"] = True
    if receipt_ap is not None:
        labels["result"] = receipt_ap

    card = make_card1(sid, phase=phase, labels=labels, updated_at=phase_at)
    if outcome is not None:
        card["episode"]["outcome"] = outcome
    facts = {
        "card1": card,
        "labels": dict(labels),
        "metadata": dict(labels),
    }
    state = "ended" if ended_at is not None else ("active" if phase in ("starting", "running", "waiting") else "idle")
    with store.write("meta") as tx:
        tx.execute(
            "INSERT OR REPLACE INTO meta_sessions("
            "id, backend, kind, program, socket, parent, role, title, created, recency, "
            "state, phase, phase_at, ended_at, facts"
            ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                sid, backend, "manager_fork", None, None, forked_from, "fork", title,
                created, phase_at, state, phase, phase_at, ended_at, json.dumps(facts),
            ),
        )


def _insert_doorbell_watch(
    store: Store,
    *,
    target: str,
    state: str,
    closed_at: float | None,
    doorbell: bool = True,
    handed_over: bool = False,
) -> None:
    """Insert an sb_watches mirror row honoring [ap:0119JT] Note 3 (body.doorbell == True)."""
    sb_watches.ensure(store)
    body = {"doorbell": True, "pid": 42424, "conversation": CC_MGR} if doorbell else {}
    if handed_over:
        body["handed_over"] = True
    key = f"doorbell:{target}:{CC_MGR}:{'bell' if doorbell else 'wait'}"
    with store.write("sb") as tx:
        tx.execute(
            "INSERT INTO sb_watches(key, program, target, socket, owner, grp, opened_by, opened_at, "
            "state, closed_at, facts, mark, body, rule, mode) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                key, None, target, None, f"session:{CC_MGR}", None, "Manager", T0 - 500,
                state, closed_at, None, None, json.dumps(body), "doorbell", "mirror",
            ),
        )


# ---------------------------------------------------------------------------
# 1. seat_roles.py pure stdlib + TOML registries + fail-closed corruption checks
# ---------------------------------------------------------------------------

def test_at_t3_06_seat_roles_bare_python3_I_stdlib_and_api():
    assert (REPO / "config" / "seat_roles.toml").is_file()
    assert (REPO / "config" / "launch_modes.toml").is_file()
    assert not (REPO / "config" / "seat_roles.json").exists(), "N6: zero JSON twin for seat_roles.toml"
    assert not (REPO / "config" / "launch_modes.json").exists(), "N6: zero JSON twin for launch_modes.toml"

    # Bare python3 -I import check: zero engine.* imports, pure stdlib tomllib
    proc = subprocess.run(
        [
            sys.executable, "-I", "-c",
            f"import sys; sys.path.insert(0, {str(SCRIPTS)!r}); "
            "import seat_roles; "
            "assert seat_roles.SEAT_ROLES == ('worker', 'helper', 'base', 'desk-run', 'desk-explain', 'desk-grill'); "
            "assert seat_roles.LAUNCH_ROLES == ('conductor', 'worker', 'helper', 'base', 'desk-run', 'desk-explain', 'desk-grill'); "
            "assert not any(m == 'engine' or m.startswith('engine.') for m in sys.modules); "
            "assert seat_roles.default_fork_doorbell() == 'auto'; "
            "assert set(seat_roles.fork_doorbells()) == {'auto', 'launch', 'program'}; "
            "assert seat_roles.fork_receipt_tag('quick_fork') == 'prog-fork-result'; "
            "assert seat_roles.fork_receipt_tag('forklift') == 'prog-forklift'",
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, f"Bare python3 -I seat_roles check failed: {proc.stderr}"

    seat_roles = importlib.import_module("seat_roles")
    assert seat_roles.all_seat_roles() == ("manager", "conductor", "worker", "helper", "base", "standing", "desk-run", "desk-explain", "desk-grill")
    assert seat_roles.concurrency_capped_roles() == ("worker", "helper", "base", "desk-run", "desk-explain", "desk-grill")
    assert seat_roles.launchable_roles() == ("conductor", "worker", "helper", "base", "desk-run", "desk-explain", "desk-grill")
    assert set(seat_roles.launch_modes()) == {"quick", "conductor", "dispatch", "fork", "forklift", "base", "standing"}
    assert set(seat_roles.fork_kinds()) == {"quick_fork", "forklift"}
    assert set(seat_roles.route_kinds()) == {"steered", "waiting", "ask_dan", "launched", "boom", "done"}
    assert set(seat_roles.program_dispositions()) == {"engaged", "resumed", "created", "declined", "none"}
    assert seat_roles.normalize_launch_modes(None) == ("quick",)
    assert seat_roles.normalize_launch_modes(["quick", "conductor"]) == ("quick", "conductor")


def test_at_t3_06_seat_roles_corrupt_toml_and_subset_violations_fail_closed(tmp_path):
    seat_roles = importlib.import_module("seat_roles")

    bad_toml = tmp_path / "bad_roles.toml"
    bad_toml.write_text("schema_version = [unclosed", encoding="utf-8")
    with pytest.raises(seat_roles.InvalidSeatRolesConfig):
        seat_roles.concurrency_capped_roles(path=bad_toml)

    bad_version = tmp_path / "wrong_ver.toml"
    bad_version.write_text(
        'schema_version = 99\n[roles]\nall = ["worker"]\nlaunchable_by_script = ["worker"]\n'
        'concurrency_capped = ["worker"]\nmanager_only = []\n',
        encoding="utf-8",
    )
    with pytest.raises(seat_roles.InvalidSeatRolesConfig):
        seat_roles.concurrency_capped_roles(path=bad_version)

    # Subset invariant violation: concurrency_capped NOT subset of launchable_by_script
    bad_subset = tmp_path / "bad_subset.toml"
    bad_subset.write_text(
        'schema_version = 1\n[roles]\nall = ["manager", "worker"]\n'
        'launchable_by_script = ["worker"]\nconcurrency_capped = ["manager"]\nmanager_only = ["manager"]\n',
        encoding="utf-8",
    )
    with pytest.raises(seat_roles.InvalidSeatRolesConfig):
        seat_roles.concurrency_capped_roles(path=bad_subset)

    bad_modes = tmp_path / "bad_modes.toml"
    bad_modes.write_text("schema_version = 2\n[modes]\nvalues = ['quick']\n", encoding="utf-8")
    with pytest.raises(seat_roles.InvalidLaunchModesConfig):
        seat_roles.launch_modes(path=bad_modes)


# ---------------------------------------------------------------------------
# 2. ForkReports atomic CAS writer, H19 validation, deterministic renderer
# ---------------------------------------------------------------------------

def test_at_t3_06_fork_reports_record_cas_validation_and_renderer():
    forks = importlib.import_module("engine.seats.forks")
    assert forks.SCHEMA_NAME == "seats.forks"

    store = Store.memory()
    fr = forks.ForkReports(store)

    rec = fr.record(
        CC_FORK_1,
        manager_session_num=397,
        manager_session_sub="a",
        manager_session_id=CC_MGR,
        fork_kind="forklift",
        route_kind="launched",
        route_summary="Launched quick program",
        ring_mode="at_end",
        ring_reason="Quick program runs short",
        receipt_ap="[ap:RCPT01]",
        human_page_ap="[ap:HUMN01]",
        programs=[
            {"program_ap": "[ap:PRG001]", "disposition": "created", "note": "Started quick program"},
            {"program_ap": None, "disposition": "none", "note": "No other programs touched"},
        ],
        reported_at=T0,
    )
    assert rec["fork_session"] == CC_FORK_1
    assert rec["version"] == 1
    assert rec["ring_mode"] == "at_end"
    assert rec["route_kind"] == "launched"

    # Verify rows committed in seats_fork_reports + seats_fork_programs + fork.reported event
    rows = store.read("SELECT fork_session, manager_session_num, manager_session_sub, ring_mode, version FROM seats_fork_reports")
    assert len(rows) == 1 and tuple(rows[0]) == (CC_FORK_1, 397, "a", "at_end", 1)
    progs = store.read("SELECT seq, program_ap, disposition FROM seats_fork_programs WHERE fork_session=? ORDER BY seq", (CC_FORK_1,))
    assert [tuple(r) for r in progs] == [(1, "[ap:PRG001]", "created"), (2, None, "none")]
    events = store.read("SELECT kind FROM engine_events WHERE kind = 'fork.reported'")
    assert len(events) >= 1

    # CAS version conflict rejected
    conflict_cls = getattr(forks, "SeatsConflict", Exception)
    with pytest.raises(conflict_cls):
        fr.record(
            CC_FORK_1,
            manager_session_num=397,
            manager_session_sub="a",
            manager_session_id=CC_MGR,
            fork_kind="forklift",
            route_kind="done",
            reported_at=T0 + 10,
            expected_version=99,
        )

    # Correct expected_version advances version cleanly
    rec2 = fr.record(
        CC_FORK_1,
        manager_session_num=397,
        manager_session_sub="a",
        manager_session_id=CC_MGR,
        fork_kind="forklift",
        route_kind="done",
        ring_mode="now",
        receipt_ap="[ap:RCPT01]",
        human_page_ap="[ap:HUMN01]",
        programs=[{"program_ap": "[ap:PRG001]", "disposition": "engaged", "note": "Updated"}],
        reported_at=T0 + 20,
        expected_version=1,
    )
    assert rec2["version"] == 2

    # H19 / enum validation rejects bad session ID, bad AP-ID, bad route_kind, bad ring_mode
    with pytest.raises(Exception):
        fr.record("not-a-valid-sid", manager_session_num=1, manager_session_id=CC_MGR,
                  fork_kind="quick_fork", route_kind="done", reported_at=T0)
    with pytest.raises(Exception):
        fr.record(CC_FORK_2, manager_session_num=1, manager_session_id=CC_MGR,
                  fork_kind="quick_fork", route_kind="done", receipt_ap="bad-ap", reported_at=T0)
    with pytest.raises(Exception):
        fr.record(CC_FORK_2, manager_session_num=1, manager_session_id=CC_MGR,
                  fork_kind="quick_fork", route_kind="bogus_route", reported_at=T0)

    # Deterministic one-way Markdown renderer preserves ROUTE:, Programs:, For the human ->, RING:
    md1 = forks.render_report_markdown(rec)
    md2 = forks.render_report_markdown(rec)
    assert md1 == md2
    assert "ROUTE:" in md1
    assert "Programs:" in md1
    assert "[ap:PRG001]" in md1
    assert "For the human → [ap:HUMN01]" in md1
    assert "RING:" in md1


# ---------------------------------------------------------------------------
# 3. forks_migrate.import_inflight: all receipt forms, 5-way cohort, 3-runtime RING
# ---------------------------------------------------------------------------

def test_at_t3_06_forks_migrate_receipt_forms_5_way_cohort_and_idempotency(monkeypatch):
    forks = importlib.import_module("engine.seats.forks")
    forks_migrate = importlib.import_module("engine.seats.forks_migrate")
    import oc_claude
    import oc_seat

    store = make_meta_store(now=T0)
    sb_watches.ensure(store)
    forks.ForkReports(store)  # ensure seats.forks schema

    # Parent Manager session row (for fallback resolution when fork lacks manager_session)
    with store.write("meta") as tx:
        mgr_card = make_card1(CC_MGR, phase="done", labels={"kind": "manager", "manager_session": "Manager-Session-397"}, updated_at=T0 - 1000)
        tx.execute(
            "INSERT OR REPLACE INTO meta_sessions(id, backend, kind, title, created, recency, state, phase, phase_at, facts) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (CC_MGR, "claude", "manager", "Manager-Session-397", T0 - 2000, T0 - 100, "idle", "done", T0 - 100,
             json.dumps({"card1": mgr_card, "labels": {"manager_session": "Manager-Session-397"}})),
        )

    # Cohort member 1: already_imported
    _seed_fork_session(store, CC_FORK_1, phase="done", receipt_ap="[ap:RCPT01]")
    forks.ForkReports(store).record(
        CC_FORK_1, manager_session_num=397, manager_session_id=CC_MGR,
        fork_kind="quick_fork", route_kind="done", ring_mode="now",
        receipt_ap="[ap:RCPT01]", reported_at=T0 - 200,
    )

    # Cohort member 2: settled (phase='done', ended_at=None [Note 2], closed doorbell with body.doorbell=True [Note 3])
    _seed_fork_session(store, CC_FORK_SETTLED, phase="done", phase_at=T0 - 300, ended_at=None, receipt_ap="[ap:RCPT04]")
    _insert_doorbell_watch(store, target=CC_FORK_SETTLED, state="closed", closed_at=T0 - 250, doorbell=True)

    # Cohort member 3: crashed_unreported (phase='attention' AND phase='gone' from host prune) — must skip non-fatally!
    _seed_fork_session(store, CC_FORK_CRASHED, phase="attention", phase_at=T0 - 200, outcome="interrupted", receipt_ap="[ap:RCPT05]")
    _seed_fork_session(store, CC_FORK_GONE, phase="gone", phase_at=T0 - 180, receipt_ap="[ap:RCPT06]")

    # Cohort member 4: unsettled ROUTE: PROCEED + free-form Programs + ordinal-less Worker line
    _seed_fork_session(
        store, CC_FORK_2, phase="done", manager_session="Manager-Session-397",
        forked_from=CC_MGR, title="Fork work without ordinal in title", receipt_ap="[ap:RCPT02]",
    )
    # Plain non-doorbell wait mirror (body == {}) must NOT falsely classify CC_FORK_2 as settled [Note 3]!
    _insert_doorbell_watch(store, target=CC_FORK_2, state="closed", closed_at=T0 - 50, doorbell=False)

    # Cohort member 5: unsettled ROUTE: PROCEED+NOTE + free-form bullet without [ap:...]
    _seed_fork_session(
        store, CC_FORK_3, phase="done", manager_session=None,
        forked_from=CC_MGR, title="Restated fork without ordinal", receipt_ap="[ap:RCPT03]",
    )

    # Cohort member 6 (OpenCode): healthy restated no-ROUTE: final message with RING: AT END
    _seed_fork_session(
        store, SES_FORK, phase="done", manager_session="Manager-Session-397",
        forked_from=CC_MGR, title="OpenCode Manager fork", receipt_ap="[ap:RCPT07]",
    )

    # Cohort member 7 (Antigravity): ROUTE: STEERED (pending) with RING: AT END
    _seed_fork_session(
        store, AGY_FORK, phase="done", manager_session="Manager-Session-397",
        forked_from=CC_MGR, title="Neon Manager fork", receipt_ap="[ap:RCPT08]",
    )

    claude_replies = {
        CC_FORK_2: (
            "[ap:RCPT02]\n"
            "ROUTE: PROCEED\n"
            "Worker: cc-worker · fork of the Manager\n"
            "For the human → [ap:HUMN02]\n"
            "RING: AT END · quick program runs under 5 minutes\n"
            "Programs:\n"
            "- launched [ap:PRG002] · Quick build · Started clean\n"
            "- checked status with no program handle\n"
        ),
        CC_FORK_3: (
            "[ap:RCPT03]\n"
            "ROUTE: PROCEED+NOTE · compared both paths\n"
            "For the human → [ap:HUMN03]\n"
            "RING: NOW · immediate review\n"
            "Programs:\n"
            "- engaged [ap:PRG003] · Existing program · Updated card\n"
        ),
        CC_FORK_SETTLED: "[ap:RCPT04]\nROUTE: PROCEED\nPrograms:\n- none\n",
        CC_FORK_CRASHED: "",
        CC_FORK_GONE: "",
    }

    monkeypatch.setattr(oc_seat, "live_manager_forks", lambda *a, **k: [])
    monkeypatch.setattr(oc_seat, "launched_conductors", lambda sid, *a, **k: ([], None))
    monkeypatch.setattr(oc_claude, "status", lambda sid, *a, **k: {"last_result": {"result": claude_replies.get(sid, "")}})
    monkeypatch.setattr(
        oc_seat, "oc_messages",
        lambda sid, *a, **k: [
            {"info": {"role": "user"}, "parts": [{"type": "text", "text": "go"}]},
            {"info": {"role": "assistant"}, "parts": [{"type": "text", "text": (
                "[ap:RCPT07]\n"
                "Healthy restated final reply with no ROUTE line.\n"
                "RING: AT END · short run\n"
                "Programs:\n"
                "- reopened [ap:PRG007] · Reopened program\n"
            )}]},
        ] if sid == SES_FORK else [],
    )
    import oc_agy
    monkeypatch.setattr(
        oc_agy, "turn_reply",
        lambda *a, **k: {"text": (
            "[ap:RCPT08]\n"
            "ROUTE: STEERED → [ap:PRG008] (pending relay)\n"
            "Conductor busy on current unit.\n"
            "RING: AT END · waiting on relay\n"
            "Programs:\n"
            "- engaged [ap:PRG008] · Steered program\n"
        )},
        raising=False,
    )
    if hasattr(oc_agy, "status"):
        monkeypatch.setattr(oc_agy, "status", lambda sid, *a, **k: {"last_input_uuid": "in-1", "last_words": ""}, raising=False)

    # Dry-run writes nothing
    dry = forks_migrate.import_inflight(store, since_hours=24, apply=False)
    assert isinstance(dry, dict)
    assert store.read("SELECT COUNT(*) FROM seats_fork_reports")[0][0] == 1  # only already_imported CC_FORK_1

    # Apply commits all 4 unsettled forks in one transaction, skips settled & crashed/gone non-fatally
    applied = forks_migrate.import_inflight(store, since_hours=24, apply=True)
    assert isinstance(applied, dict)
    imported_ids = {
        row[0] for row in store.read("SELECT fork_session FROM seats_fork_reports")
    }
    assert {CC_FORK_1, CC_FORK_2, CC_FORK_3, SES_FORK, AGY_FORK} <= imported_ids
    assert CC_FORK_SETTLED not in imported_ids
    assert CC_FORK_CRASHED not in imported_ids
    assert CC_FORK_GONE not in imported_ids

    # Check exact parsed columns
    r2 = dict(store.read("SELECT * FROM seats_fork_reports WHERE fork_session=?", (CC_FORK_2,))[0])
    assert r2["manager_session_num"] == 397
    assert r2["manager_session_id"] == CC_MGR
    assert r2["ring_mode"] == "at_end"
    assert r2["route_kind"] == "launched"  # 'launched [ap:PRG002]' -> created -> launched
    p2 = [tuple(r) for r in store.read(
        "SELECT seq, program_ap, disposition FROM seats_fork_programs WHERE fork_session=? ORDER BY seq",
        (CC_FORK_2,),
    )]
    assert p2 == [(1, "[ap:PRG002]", "created"), (2, None, "none")]

    r_ses = dict(store.read("SELECT * FROM seats_fork_reports WHERE fork_session=?", (SES_FORK,))[0])
    assert r_ses["ring_mode"] == "at_end"
    assert r_ses["route_kind"] == "done"

    r_agy = dict(store.read("SELECT * FROM seats_fork_reports WHERE fork_session=?", (AGY_FORK,))[0])
    assert r_agy["ring_mode"] == "at_end"
    assert r_agy["route_kind"] == "steered"

    # Second apply is idempotent (clean no-op)
    again = forks_migrate.import_inflight(store, since_hours=24, apply=True)
    assert store.read("SELECT COUNT(*) FROM seats_fork_reports")[0][0] == len(imported_ids)
    assert not again.get("imported")


def test_at_t3_06_forks_migrate_refusals_and_ring_precedence(monkeypatch):
    forks = importlib.import_module("engine.seats.forks")
    forks_migrate = importlib.import_module("engine.seats.forks_migrate")
    import oc_claude
    import oc_seat

    monkeypatch.setattr(oc_seat, "live_manager_forks", lambda *a, **k: [])
    monkeypatch.setattr(oc_seat, "launched_conductors", lambda sid, *a, **k: ([], None))

    # 1. still_running refuses with ForkStillRunning and zero writes
    store_run = make_meta_store(now=T0)
    sb_watches.ensure(store_run)
    forks.ForkReports(store_run)
    _seed_fork_session(store_run, CC_FORK_RUNNING, phase="running", receipt_ap="[ap:RCPT99]")
    with pytest.raises(forks_migrate.ForkStillRunning):
        forks_migrate.import_inflight(store_run, since_hours=24, apply=True)
    assert store_run.read("SELECT COUNT(*) FROM seats_fork_reports")[0][0] == 0

    # 2. Unrecognized explicit ROUTE: token aborts entire tx with UnparseableForkReceipt and zero writes
    store_bad = make_meta_store(now=T0)
    sb_watches.ensure(store_bad)
    forks.ForkReports(store_bad)
    _seed_fork_session(store_bad, CC_FORK_1, phase="done", receipt_ap="[ap:RCPT10]")
    _seed_fork_session(store_bad, CC_FORK_2, phase="done", receipt_ap="[ap:RCPT11]")
    monkeypatch.setattr(
        oc_claude, "status",
        lambda sid, *a, **k: {"last_result": {"result": (
            "[ap:RCPT10]\nROUTE: PROCEED\nPrograms:\n- none\n"
            if sid == CC_FORK_1 else
            "[ap:RCPT11]\nROUTE: COMPLETELY_UNKNOWN_TOKEN\nPrograms:\n- none\n"
        )}},
    )
    with pytest.raises(forks_migrate.UnparseableForkReceipt):
        forks_migrate.import_inflight(store_bad, since_hours=24, apply=True)
    assert store_bad.read("SELECT COUNT(*) FROM seats_fork_reports")[0][0] == 0

    # 3. Unavailable native runtime store fails closed ForkSourceUnavailable (zero writes)
    store_unavail = make_meta_store(now=T0)
    sb_watches.ensure(store_unavail)
    forks.ForkReports(store_unavail)
    _seed_fork_session(store_unavail, CC_FORK_1, phase="done", receipt_ap="[ap:RCPT12]")

    def _boom_status(*a, **k):
        raise RuntimeError("Claude host socket unreachable")

    monkeypatch.setattr(oc_claude, "status", _boom_status)
    with pytest.raises(forks_migrate.ForkSourceUnavailable):
        forks_migrate.import_inflight(store_unavail, since_hours=24, apply=True)
    assert store_unavail.read("SELECT COUNT(*) FROM seats_fork_reports")[0][0] == 0

    # 4. RING: NOW beats RING: AT END in final message (and final message beats disagreeing Workflowy receipt)
    store_ring = make_meta_store(now=T0)
    sb_watches.ensure(store_ring)
    forks.ForkReports(store_ring)
    _seed_fork_session(store_ring, CC_FORK_1, phase="done", receipt_ap="[ap:RCPT13]")
    monkeypatch.setattr(
        oc_claude, "status",
        lambda sid, *a, **k: {"last_result": {"result": (
            "[ap:RCPT13]\nROUTE: PROCEED\nRING: AT END · earlier note\nRING: NOW · escalated\n"
            "Programs:\n- none\n"
        )}},
    )
    forks_migrate.import_inflight(store_ring, since_hours=24, apply=True)
    ring_row = store_ring.read("SELECT ring_mode FROM seats_fork_reports WHERE fork_session=?", (CC_FORK_1,))
    assert ring_row[0][0] == "now"
