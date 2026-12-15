"""Contract tests for Unit 6 checkpoint 6c: retained keep job, reconcile_step, prune_step, and systemd units.

Covers U6-P9 (bounded reconcile_step & prune_step strictly over alloc's own rows, OS-attested
job:oc-allocator-loop via oc_allocator.keep with own_failure Mail notice, and systemd unit files),
U6-P5 (oc_allocator_queue.lifecycle no-auto-create), and U6-P6/Q3 (config/allocator-providers.json
openrouter_dollars_a_day removal). Strictly offline against tmp_path / Store.memory().
"""
from __future__ import annotations

import ast
import json
import os
from pathlib import Path

import pytest

import allocator_providers
from engine import identity as engine_identity
from engine.alloc.store import Allocator, KEEP_JOB_ACTOR, PRUNE_DIRECTIVE_SECONDS
from engine.room import Room
from engine.state.schema import ensure as ensure_state
from engine.store import Store
import oc_allocator

SCRIPTS = Path(__file__).resolve().parent
REPO = SCRIPTS.parent


def _seed_queue(tx, queue_key: str, program: str | None = None, now: float = 1000.0) -> None:
    tx.execute(
        "INSERT INTO alloc_queue("
        "queue_key, program, words, note, class, care, state, unlined, audit_final, "
        "start_cmd_json, sort_order, version, updated_at, updated_by"
        ") VALUES (?, ?, '', '', 'important', 'flexible', 'active', 0, 0, '[]', 0, 1, ?, 'cc-seed')",
        (queue_key, program, now),
    )


def _seed_hold(
    tx,
    hold_id: str,
    queue_key: str,
    *,
    program: str | None = None,
    state: str = "active",
    release_kind: str = "at",
    release_at: float | None = None,
    released_at: float | None = None,
    released_by: str | None = None,
    held_at: float = 100.0,
) -> None:
    tx.execute(
        "INSERT INTO alloc_holds("
        "hold_id, queue_key, program, state, owner_seat, created_by, held_at, release_kind, "
        "release_at, reason_text, released_at, released_by, version, updated_at, updated_by"
        ") VALUES (?, ?, ?, ?, 'role:primary', 'cc-seed', ?, ?, ?, 'reason', ?, ?, 1, ?, 'cc-seed')",
        (hold_id, queue_key, program, state, held_at, release_kind, release_at, released_at, released_by, held_at),
    )


def _seed_spike(
    tx,
    spike_id: str,
    *,
    starts_at: float,
    release_by: float,
    state: str = "pending",
    cancelled_at: float | None = None,
    cancelled_by: str | None = None,
) -> None:
    tx.execute(
        "INSERT INTO alloc_spikes("
        "spike_id, label, starts_at, release_by, pace, state, cancelled_at, cancelled_by, "
        "note, version, updated_at, updated_by"
        ") VALUES (?, ?, ?, ?, 0.5, ?, ?, ?, '', 1, ?, 'cc-seed')",
        (spike_id, spike_id, starts_at, release_by, state, cancelled_at, cancelled_by, starts_at),
    )


def _setup_attested_cgroup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, unit_line: str) -> None:
    cg_file = tmp_path / "self-cgroup"
    cg_file.write_text(unit_line, encoding="utf-8")
    ns_link = tmp_path / "ns-cgroup"
    if ns_link.exists() or ns_link.is_symlink():
        ns_link.unlink()
    os.symlink(engine_identity.INIT_CGROUP_NS, ns_link)
    monkeypatch.setattr(engine_identity, "DEFAULT_CGROUP_FILE", cg_file)
    monkeypatch.setattr(engine_identity, "DEFAULT_NS_LINK", ns_link)


def test_hold_released_by_its_own_time():
    """reconcile_step releases only active release_kind='at' holds with release_at <= now, stamping job:oc-allocator-loop."""
    store = Store.memory()
    try:
        alloc = Allocator(store)
        now = 2000.0
        with store.write("alloc") as tx:
            for key, prog in (
                ("q-due", "[ap:HLD001]"),
                ("q-fut", "[ap:HLD002]"),
                ("q-man", "[ap:HLD003]"),
                ("q-sea", "[ap:HLD004]"),
                ("q-res", "[ap:HLD005]"),
            ):
                _seed_queue(tx, key, prog, now=100.0)
            _seed_hold(tx, "h-due", "q-due", program="[ap:HLD001]", release_kind="at", release_at=1500.0)
            _seed_hold(tx, "h-fut", "q-fut", program="[ap:HLD002]", release_kind="at", release_at=2500.0)
            _seed_hold(tx, "h-man", "q-man", program="[ap:HLD003]", release_kind="manual")
            _seed_hold(tx, "h-sea", "q-sea", program="[ap:HLD004]", release_kind="sealed")
            _seed_hold(tx, "h-res", "q-res", program="[ap:HLD005]", release_kind="resume")

        result = alloc.reconcile_step(now=now)
        assert result == {"released_holds": 1, "advanced_spikes": 0}

        rows = {row["hold_id"]: dict(row) for row in store.read("SELECT * FROM alloc_holds")}
        assert rows["h-due"]["state"] == "released"
        assert rows["h-due"]["released_at"] == now
        assert rows["h-due"]["released_by"] == KEEP_JOB_ACTOR
        assert rows["h-due"]["updated_at"] == now
        assert rows["h-due"]["updated_by"] == KEEP_JOB_ACTOR
        assert rows["h-due"]["version"] == 2
        for kept in ("h-fut", "h-man", "h-sea", "h-res"):
            assert rows[kept]["state"] == "active"
            assert rows[kept]["released_by"] is None
    finally:
        store.close()


def test_keep_job_reads_no_lifecycle():
    """reconcile_step never reads programs.lifecycle or releases sealed holds / sealed program queue rows."""
    store = Store.memory()
    try:
        ensure_state(store)
        alloc = Allocator(store)
        with store.write("state") as tx:
            tx.execute("INSERT INTO programs(id, kind, lifecycle) VALUES ('[ap:SEAL01]', 'full', 'sealed')")
            tx.execute("INSERT INTO programs(id, kind, lifecycle) VALUES ('[ap:WAIT01]', 'full', 'open')")
        with store.write("alloc") as tx:
            _seed_queue(tx, "q-sealed", "[ap:SEAL01]")
            _seed_queue(tx, "q-wait", "[ap:WAIT01]")
            _seed_hold(tx, "h-sealed", "q-wait", program="[ap:WAIT01]", release_kind="sealed")
            tx.execute(
                "INSERT INTO alloc_hold_blockers(hold_id, blocker_program) VALUES ('h-sealed', '[ap:SEAL01]')"
            )

        sql_seen: list[str] = []
        store.db.set_trace_callback(sql_seen.append)
        try:
            result = alloc.reconcile_step(now=5000.0)
        finally:
            store.db.set_trace_callback(None)

        assert result == {"released_holds": 0, "advanced_spikes": 0}
        hold = store.read("SELECT state FROM alloc_holds WHERE hold_id='h-sealed'")[0]
        assert hold["state"] == "active"
        assert len(store.read("SELECT * FROM alloc_queue WHERE program='[ap:SEAL01]'")) == 1
        joined = "\n".join(sql_seen).lower()
        for forbidden_table in ("programs", "sessions", "messages"):
            assert f"from {forbidden_table}" not in joined
            assert f"join {forbidden_table}" not in joined
    finally:
        store.close()


def test_spike_ends_by_its_own_time():
    """reconcile_step advances pending -> late at starts_at and pending/late -> expired at release_by, ignoring cancelled spikes."""
    store = Store.memory()
    try:
        alloc = Allocator(store)
        now = 2000.0
        with store.write("alloc") as tx:
            _seed_spike(tx, "spk-to-late", starts_at=1500.0, release_by=3000.0, state="pending")
            _seed_spike(tx, "spk-late-exp", starts_at=1000.0, release_by=1800.0, state="late")
            _seed_spike(tx, "spk-pend-exp", starts_at=1000.0, release_by=2000.0, state="pending")
            _seed_spike(
                tx,
                "spk-cancelled",
                starts_at=1000.0,
                release_by=1500.0,
                state="pending",
                cancelled_at=1100.0,
                cancelled_by="cc-dan",
            )
            _seed_spike(tx, "spk-future", starts_at=2500.0, release_by=3500.0, state="pending")

        result = alloc.reconcile_step(now=now)
        assert result == {"released_holds": 0, "advanced_spikes": 3}

        rows = {row["spike_id"]: dict(row) for row in store.read("SELECT * FROM alloc_spikes")}
        assert rows["spk-to-late"]["state"] == "late"
        assert rows["spk-to-late"]["updated_by"] == KEEP_JOB_ACTOR
        assert rows["spk-to-late"]["version"] == 2
        assert rows["spk-late-exp"]["state"] == "expired"
        assert rows["spk-late-exp"]["updated_by"] == KEEP_JOB_ACTOR
        assert rows["spk-pend-exp"]["state"] == "expired"
        assert rows["spk-pend-exp"]["updated_by"] == KEEP_JOB_ACTOR
        assert rows["spk-cancelled"]["state"] == "pending"
        assert rows["spk-cancelled"]["version"] == 1
        assert rows["spk-future"]["state"] == "pending"
        assert all(row["state"] != "started" for row in rows.values())
    finally:
        store.close()


def test_prune_never_deletes_effective_directive():
    """prune_step deletes >90d superseded directives, released/lifted holds, and expired spikes; never effective directives, policy, or global closures."""
    store = Store.memory()
    try:
        alloc = Allocator(store)
        now = 1_800_000_000.0
        old = now - PRUNE_DIRECTIVE_SECONDS - 100.0
        fresh = now - 3600.0
        sha = "c" * 64
        with store.write("alloc") as tx:
            tx.execute(
                "INSERT INTO alloc_program_policy(program, state, updated_by, updated_at, version) "
                "VALUES ('[ap:PRN001]', 'active', 'cc-alloc', ?, 2)",
                (old,),
            )
            tx.execute(
                "INSERT INTO alloc_global_closures(id, closed_families, version, updated_by, updated_at) "
                "VALUES (1, '[\"go\"]', 1, 'cc-alloc', ?)",
                (old,),
            )
            tx.execute(
                "INSERT INTO alloc_directives("
                "directive_id, directive_version, payload_sha256, program, verb, disposition, "
                "supersedes_directive_id, message_id, has_lines, lines, lines_held_by_dan, "
                "has_audit_level, audit_level, has_seats, has_closed_families, closed_families_json, "
                "has_wait, wait_until, wait_reason, wait_account, why, "
                "has_line_summary, line_summary, has_message_body, message_body, created_at, created_by"
                ") VALUES ("
                "'d-sup-old', 1, ?, '[ap:PRN001]', 'run', 'superseded', NULL, 'M-1', 0, NULL, 0, "
                "0, NULL, 1, 0, NULL, 0, NULL, '', '', 'old', 0, NULL, 0, NULL, ?, 'cc-alloc'"
                ")",
                (sha, old),
            )
            tx.execute(
                "INSERT INTO alloc_directive_seats(directive_id, role_or_ladder, rank_order, agent, account, slot_count) "
                "VALUES ('d-sup-old', 'worker', 0, 'ag-1', '', 1)"
            )
            tx.execute(
                "INSERT INTO alloc_directives("
                "directive_id, directive_version, payload_sha256, program, verb, disposition, "
                "supersedes_directive_id, message_id, has_lines, lines, lines_held_by_dan, "
                "has_audit_level, audit_level, has_seats, has_closed_families, closed_families_json, "
                "has_wait, wait_until, wait_reason, wait_account, why, "
                "has_line_summary, line_summary, has_message_body, message_body, created_at, created_by"
                ") VALUES ("
                "'d-eff-old', 2, ?, '[ap:PRN001]', 'run', 'effective', 'd-sup-old', 'M-2', 0, NULL, 0, "
                "0, NULL, 0, 0, NULL, 0, NULL, '', '', 'still effective', 0, NULL, 0, NULL, ?, 'cc-alloc'"
                ")",
                (sha, old),
            )
            tx.execute(
                "INSERT INTO alloc_directives("
                "directive_id, directive_version, payload_sha256, program, verb, disposition, "
                "supersedes_directive_id, message_id, has_lines, lines, lines_held_by_dan, "
                "has_audit_level, audit_level, has_seats, has_closed_families, closed_families_json, "
                "has_wait, wait_until, wait_reason, wait_account, why, "
                "has_line_summary, line_summary, has_message_body, message_body, created_at, created_by"
                ") VALUES ("
                "'d-sup-fresh', 1, ?, '[ap:PRN002]', 'run', 'superseded', NULL, 'M-3', 0, NULL, 0, "
                "0, NULL, 0, 0, NULL, 0, NULL, '', '', 'recent', 0, NULL, 0, NULL, ?, 'cc-alloc'"
                ")",
                (sha, fresh),
            )
            _seed_queue(tx, "q-prn", "[ap:PRN001]", now=old)
            _seed_hold(tx, "h-rel-old", "q-prn", program="[ap:PRN001]", state="released", release_kind="manual",
                       released_at=old, released_by=KEEP_JOB_ACTOR)
            tx.execute("INSERT INTO alloc_hold_blockers(hold_id, blocker_program) VALUES ('h-rel-old', '[ap:BLK001]')")
            _seed_hold(tx, "h-lift-old", "q-prn", program="[ap:PRN001]", state="lifted", release_kind="manual",
                       released_at=old, released_by="cc-mgr")
            _seed_hold(tx, "h-rel-fresh", "q-prn", program="[ap:PRN001]", state="released", release_kind="manual",
                       released_at=fresh, released_by=KEEP_JOB_ACTOR)
            _seed_spike(tx, "spk-exp-old", starts_at=old - 1000.0, release_by=old, state="expired")
            tx.execute("INSERT INTO alloc_spike_programs(spike_id, program) VALUES ('spk-exp-old', '[ap:PRN001]')")
            tx.execute("INSERT INTO alloc_spike_families(spike_id, family) VALUES ('spk-exp-old', 'claude')")
            _seed_spike(tx, "spk-exp-fresh", starts_at=fresh - 1000.0, release_by=fresh, state="expired")

        res = alloc.prune_step(now=now)
        assert res.deleted == 4
        assert res.exhausted is False

        dirs = {row["directive_id"]: dict(row) for row in store.read("SELECT * FROM alloc_directives")}
        assert set(dirs) == {"d-eff-old", "d-sup-fresh"}
        assert dirs["d-eff-old"]["supersedes_directive_id"] is None
        assert store.read("SELECT * FROM alloc_directive_seats WHERE directive_id='d-sup-old'") == []

        holds = {row["hold_id"] for row in store.read("SELECT hold_id FROM alloc_holds")}
        assert holds == {"h-rel-fresh"}
        assert store.read("SELECT * FROM alloc_hold_blockers WHERE hold_id='h-rel-old'") == []

        spikes = {row["spike_id"] for row in store.read("SELECT spike_id FROM alloc_spikes")}
        assert spikes == {"spk-exp-fresh"}
        assert store.read("SELECT * FROM alloc_spike_programs WHERE spike_id='spk-exp-old'") == []
        assert store.read("SELECT * FROM alloc_spike_families WHERE spike_id='spk-exp-old'") == []

        assert len(store.read("SELECT * FROM alloc_program_policy WHERE program='[ap:PRN001]'")) == 1
        assert len(store.read("SELECT * FROM alloc_global_closures WHERE id=1")) == 1
    finally:
        store.close()


def test_failure_sent_as_the_job(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """oc_allocator.keep refuses unattested/wrong units and commits an own_failure notice as job:oc-allocator-loop on failure."""
    path = tmp_path / "engine.sqlite3"
    with Store.open(path) as store:
        ensure_state(store)
        Allocator(store)

        # 1. Unattested process (user slice) is refused by IdentityRefused.
        _setup_attested_cgroup(tmp_path, monkeypatch, "0::/user.slice/user-1000.scope\n")
        with pytest.raises(engine_identity.IdentityRefused) as exc_unatt:
            oc_allocator.keep(store=store, env={}, now=5000.0)
        assert exc_unatt.value.code == "not_attested"
        assert store.read("SELECT * FROM messages") == []

        # 2. Different listed systemd unit (job:oc-boom) is refused by PermissionError.
        _setup_attested_cgroup(tmp_path, monkeypatch, "0::/system.slice/oc-boom.service\n")
        with pytest.raises(PermissionError, match="job:oc-allocator-loop"):
            oc_allocator.keep(store=store, env={}, now=5000.0)
        assert store.read("SELECT * FROM messages") == []

        # 3. Attested job:oc-allocator-loop healthy pass succeeds with zero notices.
        _setup_attested_cgroup(tmp_path, monkeypatch, "0::/system.slice/oc-allocator-loop.service\n")
        ok = oc_allocator.keep(store=store, env={}, now=5000.0)
        assert ok["ok"] is True
        assert ok["reconciled"] == {"released_holds": 0, "advanced_spikes": 0}
        assert store.read("SELECT * FROM messages") == []

        # 4. Failure during reconcile_step commits one own_failure notice to role:primary as job:oc-allocator-loop and raises.
        def _boom(self, now=None, *, limit=50):
            raise RuntimeError("reconcile exploded")

        monkeypatch.setattr(Allocator, "reconcile_step", _boom)
        with pytest.raises(RuntimeError, match="reconcile exploded"):
            oc_allocator.keep(store=store, env={}, now=5100.0)

        msgs = store.read("SELECT * FROM messages")
        assert len(msgs) == 1
        msg = dict(msgs[0])
        assert msg["kind"] == "notice"
        assert msg["sender"] == KEEP_JOB_ACTOR
        assert msg["to"] == "role:primary"
        assert msg["state"] == "waiting"
        assert "reconcile exploded" in msg["body"]


def test_reconcile_step_bounded_limit_50_and_no_reader_infers_release_from_clock():
    """55 overdue 'at' holds stay active before reconcile_step (no clock inference); one pass releases 50, next releases 5."""
    store = Store.memory()
    try:
        alloc = Allocator(store)
        now = 5000.0
        with store.write("alloc") as tx:
            for idx in range(55):
                qkey = f"q-{idx:03d}"
                _seed_queue(tx, qkey, None, now=100.0)
                _seed_hold(
                    tx,
                    f"h-{idx:03d}",
                    qkey,
                    program=None,
                    release_kind="at",
                    release_at=1000.0 + idx,
                )

        # Before reconcile_step runs, all 55 overdue holds remain state='active' in SQLite and Room.
        assert store.read("SELECT COUNT(*) AS n FROM alloc_holds WHERE state='active'")[0]["n"] == 55
        room_before = Room.over(store).allocator_holds(active_only=True)
        assert room_before["ok"] is True and len(room_before["items"]) == 55

        first = alloc.reconcile_step(now=now)
        assert first == {"released_holds": 50, "advanced_spikes": 0}
        assert store.read("SELECT COUNT(*) AS n FROM alloc_holds WHERE state='active'")[0]["n"] == 5

        second = alloc.reconcile_step(now=now)
        assert second == {"released_holds": 5, "advanced_spikes": 0}
        assert store.read("SELECT COUNT(*) AS n FROM alloc_holds WHERE state='active'")[0]["n"] == 0
    finally:
        store.close()


def test_prune_step_deletes_cancelled_spikes_over_90d():
    """prune_step deletes cancelled spikes older than 90d while preserving recently cancelled spikes."""
    store = Store.memory()
    try:
        alloc = Allocator(store)
        now = 1_800_000_000.0
        old = now - PRUNE_DIRECTIVE_SECONDS - 60.0
        recent = now - 600.0
        with store.write("alloc") as tx:
            _seed_spike(
                tx,
                "spk-cancel-old",
                starts_at=old,
                release_by=now + 86400.0,
                state="pending",
                cancelled_at=old,
                cancelled_by="cc-dan",
            )
            tx.execute("INSERT INTO alloc_spike_programs(spike_id, program) VALUES ('spk-cancel-old', '[ap:SPK001]')")
            _seed_spike(
                tx,
                "spk-cancel-recent",
                starts_at=recent - 100.0,
                release_by=now + 86400.0,
                state="pending",
                cancelled_at=recent,
                cancelled_by="cc-dan",
            )

        res = alloc.prune_step(now=now)
        assert res.deleted == 1
        spikes = {row["spike_id"] for row in store.read("SELECT spike_id FROM alloc_spikes")}
        assert spikes == {"spk-cancel-recent"}
        assert store.read("SELECT * FROM alloc_spike_programs WHERE spike_id='spk-cancel-old'") == []
    finally:
        store.close()


def test_systemd_unit_files_match_locked_f5_f8_contract():
    """oc-allocator-loop.{service,timer} carry exact F5+F8 lines, # deadline basis above TimeoutStartSec=3600, and zero extra timeouts."""
    service_lines = (SCRIPTS / "systemd" / "oc-allocator-loop.service").read_text(encoding="utf-8").splitlines()
    timer_text = (SCRIPTS / "systemd" / "oc-allocator-loop.timer").read_text(encoding="utf-8")

    for required in (
        "Type=oneshot",
        "User=@USER@",
        "Group=@USER@",
        "Environment=XDG_RUNTIME_DIR=/run/user/@UID@",
        'ExecStart=/bin/bash "@OC_SH@" allocator keep',
        'ExecStopPost=/bin/bash "@OC_SH@" engine stopped',
        "TimeoutStartSec=3600",
    ):
        assert required in service_lines, f"missing service line: {required}"

    timeout_idx = service_lines.index("TimeoutStartSec=3600")
    assert timeout_idx > 0 and service_lines[timeout_idx - 1].startswith("# deadline basis:")

    service_text = "\n".join(service_lines)
    for forbidden in ("TimeoutSec=", "TimeoutStopSec=", "RuntimeMaxSec=", "WatchdogSec=", "ExitType=", "/usr/bin/timeout"):
        assert forbidden not in service_text, f"forbidden timeout/unit key present: {forbidden}"

    for required in ("OnCalendar=*:00/15", "Persistent=true", "AccuracySec=15s", "WantedBy=timers.target"):
        assert required in timer_text, f"missing timer line: {required}"


def test_lifecycle_does_not_auto_create_queue_row_on_ensure():
    """oc_allocator_queue.lifecycle never auto-creates a queue row when ensure=True without explicit changes."""
    tree = ast.parse((SCRIPTS / "oc_allocator_queue.py").read_text(encoding="utf-8"))
    lifecycle_fn = next(
        node for node in tree.body if isinstance(node, ast.AsyncFunctionDef) and node.name == "lifecycle"
    )
    ensure_names = [
        node for node in ast.walk(lifecycle_fn)
        if isinstance(node, ast.Name) and node.id == "ensure"
    ]
    assert ensure_names == [], "lifecycle must not branch on `ensure` to auto-create queue rows or warn"
    source_segment = ast.get_source_segment((SCRIPTS / "oc_allocator_queue.py").read_text(encoding="utf-8"), lifecycle_fn)
    assert "if changes:" in (source_segment or "")
    assert "if ensure or changes:" not in (source_segment or "")


def test_provider_config_drops_openrouter_daily_budget_and_loads_cleanly():
    """config/allocator-providers.json deletes defaults.openrouter_dollars_a_day while load_provider_data() stays green."""
    raw = json.loads((REPO / "config" / "allocator-providers.json").read_text(encoding="utf-8"))
    assert "openrouter_dollars_a_day" not in raw["defaults"]
    assert "landing_aim" in raw["defaults"]
    assert "hard_cap" in raw["defaults"]
    assert "claude_reserve_points_a_day" in raw["defaults"]

    loaded = allocator_providers.load_provider_data()
    assert "openrouter_dollars_a_day" not in loaded["defaults"]
    assert loaded["rules"]
