"""Targeted tests for SW-1 candidate-only `oc.sh engine seat-cutoff` and `oc-seat-cutoff.{service,timer}`
(`packet-sw1-b` LOCK [ap:WM6J6C], Design §5.1 act 6b, §3.15.5, §12 X19).

Runs against real `Store.memory()` with real `state` + `supervision` + `purge` schemas, real
`sessions.request_close(..., attested_actor=True, seat_cutoff=True)`, real F5 `X19`, and real `Mail.send`.
Zero fake modules in `sys.modules`; zero live store writes.
"""
from __future__ import annotations

import ast
import inspect
from pathlib import Path
import textwrap
from typing import Any

import pytest

import oc_engine
import seat_roles
from engine import identity
from engine.identity import INIT_CGROUP_NS
from engine.purge import schema as purge_schema
from engine.state import messages as state_messages, schema as state_schema
from engine.store import Store
from engine.supervision import schema as supervision_schema


def _memory_store() -> Store:
    store = Store.memory()
    state_schema.ensure(store)
    supervision_schema.ensure(store)
    purge_schema.ensure(store)
    return store


def _attest_unit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, unit_name: str) -> None:
    ns_link = tmp_path / f"ns_{unit_name}"
    if not ns_link.exists() and not ns_link.is_symlink():
        ns_link.symlink_to(INIT_CGROUP_NS)
    cg = tmp_path / f"cg_{unit_name}"
    cg.write_text(f"0::/system.slice/{unit_name}\n", encoding="utf-8")
    monkeypatch.setattr(identity, "DEFAULT_NS_LINK", ns_link)
    monkeypatch.setattr(identity, "DEFAULT_CGROUP_FILE", cg)


def _seed_session(
    tx: Any,
    sid: str,
    *,
    engine: str = "opencode",
    role: str = "standing",
    seat: str | None = None,
    seat_number: int | None = None,
    holds_seat: int = 0,
    started_at: float = 1000.0,
    stopped_at: float | None = None,
    covered_seq: int = 0,
    close_requested_at: float | None = None,
    generation: int | None = None,
) -> None:
    eff_generation = (None if engine == "opencode" else 1) if generation is None else generation
    tx.execute(
        """INSERT INTO sessions (
            id, engine, program, socket, parent, role,
            model, requested_model, requested_ladder, requested_rung,
            generation, pid, pid_start, boot_id, binding_sha256, spool, read_offset,
            seat, seat_number, holds_seat, seat_input,
            covered_seq, stop_kind, stopped_at,
            context_tokens, context_window, context_at,
            started_at, started_by_job, close_requested_at, close_requested_by,
            engine_session_id, program_kind, transcript_path, run_dir, run_scope,
            drained_generation, close_on_done, label, excluded_families, prompt_source
        ) VALUES (
            ?, ?, NULL, NULL, NULL, ?,
            'openai/gpt-6-1', 'openai/gpt-6-1', NULL, NULL,
            ?, NULL, NULL, NULL, NULL, NULL, NULL,
            ?, ?, ?, NULL,
            ?, NULL, ?,
            NULL, NULL, NULL,
            ?, NULL, ?, NULL,
            NULL, 'freestanding', NULL, NULL, NULL,
            NULL, 0, NULL, NULL, NULL
        )""",
        (
            sid,
            engine,
            role,
            eff_generation,
            seat,
            seat_number,
            holds_seat,
            covered_seq,
            stopped_at,
            started_at,
            close_requested_at,
        ),
    )


def _seed_passed_msg(
    tx: Any,
    *,
    key: str,
    to: str,
    passed_to: str,
    passed_seq: int = 1,
    passed_at: float = 1000.0,
    state: str = "passed",
) -> int:
    row, _ = state_messages.insert_message(
        tx,
        key=key,
        kind="steer",
        sender="cc-primary",
        to=to,
        body="item",
        delivery="steer",
        wake="now",
        now=passed_at,
    )
    mid = int(row["id"])
    if state == "passed":
        tx.execute(
            "UPDATE messages SET state = 'passed', passed_to = ?, passed_seq = ?, passed_at = ? WHERE id = ?",
            (passed_to, passed_seq, passed_at, mid),
        )
    elif state == "passing":
        tx.execute(
            """UPDATE messages
                  SET state = 'passing', claims = 1, passed_to = ?, native_id = 'nid-1',
                      claim_pid = 9999, claim_start = 12345, claim_boot = 'boot-1'
                WHERE id = ?""",
            (passed_to, mid),
        )
    return mid


def test_seat_cutoff_is_strictly_candidate_only_by_ast() -> None:
    """Veto [ap:NCDOBZ] invariant: seat_cutoff never imports seat_roles, reads cutoff_s, queries passing, or calls Room.deadline."""
    src = textwrap.dedent(inspect.getsource(oc_engine.seat_cutoff))
    tree = ast.parse(src)

    imported: set[str] = set()
    attr_names: set[str] = set()
    str_literals: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
        elif isinstance(node, ast.Attribute):
            attr_names.add(node.attr)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            str_literals.add(node.value)

    assert "seat_roles" not in imported
    assert "seat_cutoff_seconds" not in attr_names
    assert "deadline" not in attr_names
    assert "cutoff_s" not in src
    assert "seat_roles.toml" not in src
    assert "last_checkin_at" not in src
    assert "SELECT " not in src
    assert "passing" not in {s for s in str_literals if "passing_claim_in_flight" not in s}


def test_cohort_a_standing_seat_cutoff_commits_stops_outside_tx_and_notifies_primary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _attest_unit(tmp_path, monkeypatch, "oc-seat-cutoff.service")
    store = _memory_store()
    try:
        with store.write(("state", "supervision")) as tx:
            _seed_session(tx, "cc-primary", engine="claude", role="manager", seat="role:primary", seat_number=1, holds_seat=1)
            _seed_session(tx, "ses_inbox_hung", engine="opencode", role="standing", seat="role:inbox", seat_number=10, holds_seat=1, started_at=1000.0)
            _seed_passed_msg(tx, key="k-inbox-1", to="role:inbox", passed_to="ses_inbox_hung", passed_seq=1, passed_at=2000.0)
            tx.execute(
                "INSERT INTO session_supervision(session, deadline_n, deadline_id, base_gone_id, auto_resume_on_mail, last_checkin_at) "
                "VALUES ('ses_inbox_hung', 0, NULL, NULL, 0, 2100.0)"
            )

        stop_calls: list[tuple[str, bool]] = []

        def _stop(row: dict[str, Any]) -> dict[str, Any]:
            # Engine stop MUST execute outside any SQLite transaction.
            stop_calls.append((str(row["id"]), store._tx is None))
            return {"ok": True, "engine": row["engine"], "action": "interrupt"}

        res = oc_engine.seat_cutoff(store, env={}, stop_engine=_stop, clock=lambda: 2100.0 + 3600.0)
        assert res["ok"] is True and res["code"] == 0
        assert res["candidates"] == 1
        assert len(res["closed"]) == 1
        assert res["closed"][0]["session"] == "ses_inbox_hung"
        assert res["closed"][0]["stop_ok"] is True
        assert stop_calls == [("ses_inbox_hung", True)]

        srow = store.read("SELECT close_requested_at, close_requested_by FROM sessions WHERE id = 'ses_inbox_hung'")[0]
        assert srow["close_requested_at"] == 5700.0
        assert srow["close_requested_by"] == "job:oc-seat-cutoff"

        notices = store.read("SELECT key, sender, \"to\", kind, delivery, body FROM messages WHERE key = 'seat-cutoff:ses_inbox_hung'")
        assert len(notices) == 1
        assert notices[0]["sender"] == "job:oc-seat-cutoff"
        assert notices[0]["to"] == "role:primary"
        assert notices[0]["kind"] == "notice"
        assert notices[0]["delivery"] == "steer"
        assert "ses_inbox_hung" in notices[0]["body"]
        assert "engine_stop=stopped" in notices[0]["body"]
    finally:
        store.close()


def test_cohort_a_skips_not_due_no_work_passing_and_fresh_checkin_x19(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _attest_unit(tmp_path, monkeypatch, "oc-seat-cutoff.service")
    store = _memory_store()
    try:
        with store.write(("state", "supervision")) as tx:
            _seed_session(tx, "cc-primary", engine="claude", role="manager", seat="role:primary", seat_number=1, holds_seat=1)
            # 1. role:inbox -> uncovered work < 1h (cutoff_not_elapsed)
            _seed_session(tx, "ses_inbox_fresh", engine="opencode", role="standing", seat="role:inbox", seat_number=1, holds_seat=1)
            _seed_passed_msg(tx, key="k-f1", to="role:inbox", passed_to="ses_inbox_fresh", passed_seq=1, passed_at=5000.0)
            # 2. role:desk -> no uncovered work (no_uncovered_work)
            _seed_session(tx, "ses_desk_idle", engine="opencode", role="standing", seat="role:desk", seat_number=1, holds_seat=1)
            # 3. role:allocator -> old work > 1h, BUT fresh oc.sh checkin within 1h -> X19 refuses cutoff_not_elapsed!
            _seed_session(tx, "ses_alloc_checkedin", engine="opencode", role="standing", seat="role:allocator", seat_number=1, holds_seat=1)
            _seed_passed_msg(tx, key="k-a1", to="role:allocator", passed_to="ses_alloc_checkedin", passed_seq=1, passed_at=1000.0)
            tx.execute(
                "INSERT INTO session_supervision(session, deadline_n, deadline_id, base_gone_id, auto_resume_on_mail, last_checkin_at) "
                "VALUES ('ses_alloc_checkedin', 0, NULL, NULL, 0, 5500.0)"
            )

        stopped: list[Any] = []
        res = oc_engine.seat_cutoff(store, env={}, stop_engine=stopped.append, clock=lambda: 6000.0)
        assert res["ok"] is True and res["code"] == 0
        assert res["closed"] == []
        assert stopped == []
        reasons = {row["session"]: row["reason"] for row in res["skipped"]}
        assert reasons == {
            "ses_inbox_fresh": "cutoff_not_elapsed",
            "ses_desk_idle": "no_uncovered_work",
            "ses_alloc_checkedin": "cutoff_not_elapsed",
        }

        # Now add a passing claim on a due seat -> skipped cleanly as passing_claim_in_flight.
        with store.write("state") as tx:
            _seed_passed_msg(tx, key="k-passing-1", to="role:inbox", passed_to="ses_inbox_fresh", state="passing")
        res2 = oc_engine.seat_cutoff(store, env={}, stop_engine=stopped.append, clock=lambda: 20000.0)
        reasons2 = {row["session"]: row["reason"] for row in res2["skipped"]}
        assert reasons2["ses_inbox_fresh"] == "passing_claim_in_flight"
        # ses_alloc_checkedin is now > 1h past its 5500.0 checkin, so it closes on tick 2!
        assert [c["session"] for c in res2["closed"]] == ["ses_alloc_checkedin"]
    finally:
        store.close()


def test_cohort_b_desk_run_cutoff_due_and_not_due(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _attest_unit(tmp_path, monkeypatch, "oc-seat-cutoff.service")
    store = _memory_store()
    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-primary", engine="claude", role="manager", seat="role:primary", seat_number=1, holds_seat=1)
            _seed_session(tx, "cc-desk-old", engine="claude", role="desk-run", started_at=1000.0)
            _seed_session(tx, "cc-desk-young", engine="claude", role="desk-run", started_at=4000.0)

        stopped: list[str] = []
        res = oc_engine.seat_cutoff(
            store,
            env={},
            stop_engine=lambda row: stopped.append(str(row["id"])) or {"ok": True},
            clock=lambda: 4700.0,
        )
        assert res["ok"] is True and res["code"] == 0
        assert [c["session"] for c in res["closed"]] == ["cc-desk-old"]
        assert stopped == ["cc-desk-old"]
        assert [(s["session"], s["reason"]) for s in res["skipped"]] == [("cc-desk-young", "cutoff_not_elapsed")]
        assert store.read("SELECT id FROM messages WHERE key = 'seat-cutoff:cc-desk-old'")
    finally:
        store.close()


def test_engine_stop_error_preserves_committed_close_and_reports_separately(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _attest_unit(tmp_path, monkeypatch, "oc-seat-cutoff.service")
    store = _memory_store()
    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-desk-stoperr", engine="claude", role="desk-run", started_at=1000.0)

        res = oc_engine.seat_cutoff(
            store,
            env={},
            stop_engine=lambda _row: (_ for _ in ()).throw(RuntimeError("host socket refused")),
            clock=lambda: 5000.0,
        )
        assert res["ok"] is True
        assert len(res["closed"]) == 1
        assert res["closed"][0]["stop_ok"] is False
        assert "host socket refused" in (res["closed"][0]["stop_error"] or "")
        # Close committed AND primary notice names both close and stop failure separately.
        srow = store.read("SELECT close_requested_by FROM sessions WHERE id = 'cc-desk-stoperr'")[0]
        assert srow["close_requested_by"] == "job:oc-seat-cutoff"
        notice = store.read("SELECT body FROM messages WHERE key = 'seat-cutoff:cc-desk-stoperr'")[0]
        assert "committed close for session=cc-desk-stoperr" in notice["body"]
        assert "stop_failed" in notice["body"] and "host socket refused" in notice["body"]
    finally:
        store.close()


def test_hard_faults_exit_nonzero_for_config_attestation_act_and_missing_f5(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _memory_store()
    try:
        with store.write("state") as tx:
            _seed_session(tx, "ses_inbox_err", engine="opencode", role="standing", seat="role:inbox", seat_number=1, holds_seat=1)
            _seed_passed_msg(tx, key="k-err", to="role:inbox", passed_to="ses_inbox_err", passed_seq=1, passed_at=1000.0)

        # 1. Unattested caller (missing/wrong cgroup) -> non-zero exit.
        _attest_unit(tmp_path, monkeypatch, "oc-infra-watch.service")
        r_no_auth = oc_engine.seat_cutoff(store, env={}, stop_engine=lambda _r: {"ok": True}, clock=lambda: 9000.0)
        assert r_no_auth["ok"] is False and r_no_auth["code"] == 1
        assert r_no_auth["errors"][0]["code"] == "no_authority"

        # 2. Broken [seat_cutoff].cutoff_s in seat_roles.toml -> seat_cutoff_unconfigured -> non-zero exit.
        _attest_unit(tmp_path, monkeypatch, "oc-seat-cutoff.service")
        bad_roles = tmp_path / "bad_seat_roles.toml"
        real_roles_text = seat_roles.SEAT_ROLES_PATH.read_text(encoding="utf-8")
        bad_roles.write_text(real_roles_text.replace("cutoff_s = 3600", "cutoff_s = 10"), encoding="utf-8")
        monkeypatch.setattr(seat_roles, "SEAT_ROLES_PATH", bad_roles)
        r_cfg = oc_engine.seat_cutoff(store, env={}, stop_engine=lambda _r: {"ok": True}, clock=lambda: 9000.0)
        assert r_cfg["ok"] is False and r_cfg["code"] == 1
        assert r_cfg["errors"][0]["code"] == "seat_cutoff_unconfigured"
        monkeypatch.undo()

        # 3. Missing seat_cutoff_close act in ownership config -> act_not_listed -> non-zero exit.
        _attest_unit(tmp_path, monkeypatch, "oc-seat-cutoff.service")
        no_act_own = tmp_path / "no_act.toml"
        no_act_own.write_text(
            'extension_fillers = []\nmessage_key_families = []\n\n'
            '[[non_session_actors]]\nid = "job:oc-seat-cutoff"\nkind = "job"\n'
            'unit = "oc-seat-cutoff.service"\nacts = ["own_failure", "notice"]\n',
            encoding="utf-8",
        )
        monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", no_act_own)
        r_act = oc_engine.seat_cutoff(store, env={}, stop_engine=lambda _r: {"ok": True}, clock=lambda: 9000.0)
        assert r_act["ok"] is False and r_act["code"] == 1
        assert r_act["errors"][0]["code"] == "act_not_listed"

        # 4. Missing F5 X19 filler -> required_piece_missing:F5 -> non-zero exit.
        no_f5_own = tmp_path / "no_f5.toml"
        no_f5_own.write_text(
            'extension_fillers = []\nmessage_key_families = []\n\n'
            '[[non_session_actors]]\nid = "job:oc-seat-cutoff"\nkind = "job"\n'
            'unit = "oc-seat-cutoff.service"\nacts = ["own_failure", "notice", "seat_cutoff_close"]\n',
            encoding="utf-8",
        )
        monkeypatch.setattr(identity, "DEFAULT_OWNERSHIP_CONFIG", no_f5_own)
        r_f5 = oc_engine.seat_cutoff(store, env={}, stop_engine=lambda _r: {"ok": True}, clock=lambda: 9000.0)
        assert r_f5["ok"] is False and r_f5["code"] == 1
        assert r_f5["errors"][0]["code"] == "required_piece_missing:F5"
    finally:
        store.close()


def test_seat_cutoff_systemd_unit_invariants() -> None:
    svc_raw = (oc_engine.HERE / "systemd" / "oc-seat-cutoff.service").read_text(encoding="utf-8")
    assert "Type=oneshot" in svc_raw
    assert "TimeoutStartSec=3600" in svc_raw
    assert "TimeoutStopSec=3600" in svc_raw
    assert "KillMode=control-group" in svc_raw
    assert "ConditionPathExists=!/var/lib/oc-tripwire/halt.lock" in svc_raw
    assert "Environment=XDG_RUNTIME_DIR=/run/user/@UID@" in svc_raw
    assert 'ExecStart=/bin/bash "@OC_SH@" engine seat-cutoff' in svc_raw
    assert 'ExecStopPost=/bin/bash "@OC_SH@" engine stopped' in svc_raw

    timer_raw = (oc_engine.HERE / "systemd" / "oc-seat-cutoff.timer").read_text(encoding="utf-8")
    assert "OnBootSec=5min" in timer_raw
    assert "OnUnitActiveSec=5min" in timer_raw
    assert "Unit=oc-seat-cutoff.service" in timer_raw
    assert "WantedBy=timers.target" in timer_raw


def test_seat_cutoff_default_stop_delegates_to_shared_oc_seat_stop_with_tx_generation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """WO 8 (F7): default seat_cutoff reads generation in-tx via Room.session and delegates to oc_seat._stop_session_engine."""
    import oc_backend
    import oc_client
    from engine.room import Room

    # Negative postcondition: zero duplicate stop helpers or bogus stop verbs in oc_engine.py.
    engine_src = Path(oc_engine.__file__).read_text(encoding="utf-8")
    assert not hasattr(oc_engine, "_stop_session_engine")
    assert not hasattr(oc_engine, "_stop_daily_session_engine")
    assert 'client.call("stop"' not in engine_src
    assert 'operation="stop"' not in engine_src

    _attest_unit(tmp_path, monkeypatch, "oc-seat-cutoff.service")
    store = _memory_store()
    try:
        with store.write("state") as tx:
            _seed_session(tx, "cc-primary", engine="claude", role="manager", seat="role:primary", seat_number=1, holds_seat=1)
            _seed_session(tx, "cc-desk-g3", engine="claude", role="desk-run", started_at=1000.0, generation=3)
            _seed_session(tx, "agy-desk-g2", engine="antigravity", role="desk-run", started_at=1000.0, generation=2)
            _seed_session(tx, "ses_desk_ok", engine="opencode", role="desk-run", started_at=1000.0)
            _seed_session(tx, "ses_desk_500", engine="opencode", role="desk-run", started_at=1000.0)

        room_session_calls: list[tuple[str, bool, bool]] = []
        orig_room_session = Room.session

        def _spy_room_session(self: Any, session_id: str, *, tx: Any = None, live: bool = True) -> dict[str, Any]:
            room_session_calls.append((session_id, tx is not None, live))
            return orig_room_session(self, session_id, tx=tx, live=live)

        monkeypatch.setattr(Room, "session", _spy_room_session)

        host_calls: list[tuple[str, dict[str, Any], bool]] = []

        class _FakeHost:
            def call(self, verb: str, **params: Any) -> dict[str, Any]:
                host_calls.append((verb, dict(params), store._tx is None))
                return {
                    "status": "already_absent",
                    "code": None,
                    "reason": "close",
                    "pids": [],
                    "scope": "identity_carrying_only",
                    "detail": "already_absent (test fixture)",
                    "unknown_proc_entries": [],
                }

        monkeypatch.setattr(oc_backend, "connect", lambda **_kw: _FakeHost())

        oc_calls: list[tuple[str, bool]] = []

        def _fake_interrupt(sid: str) -> tuple[int, str]:
            oc_calls.append((sid, store._tx is None))
            if sid == "ses_desk_500":
                return (500, "server error")
            return (200, "{}")

        monkeypatch.setattr(oc_client, "oc_interrupt", _fake_interrupt)

        # Default production seam: stop_engine=None!
        res = oc_engine.seat_cutoff(store, env={}, clock=lambda: 5000.0)
        assert res["ok"] is True and res["code"] == 0
        by_sid = {c["session"]: c for c in res["closed"]}
        assert set(by_sid) == {"cc-desk-g3", "agy-desk-g2", "ses_desk_ok", "ses_desk_500"}

        # Every candidate read generation inside the request_close write tx with live=False.
        assert {(sid, in_tx, live) for sid, in_tx, live in room_session_calls} == {
            ("cc-desk-g3", True, False),
            ("agy-desk-g2", True, False),
            ("ses_desk_ok", True, False),
            ("ses_desk_500", True, False),
        }

        # Claude used close_session with generation=3; Neon used antigravity(operation="close") with generation=2; outside SQLite tx.
        assert ("close_session", {"session_id": "cc-desk-g3", "generation": 3}, True) in host_calls
        assert (
            "antigravity",
            {"operation": "close", "session_id": "agy-desk-g2", "generation": 2},
            True,
        ) in host_calls
        assert by_sid["cc-desk-g3"]["stop_ok"] is True
        assert by_sid["agy-desk-g2"]["stop_ok"] is True

        # OpenCode checked HTTP status loudly: 200 -> stop_ok=True, 500 -> stop_ok=False with close preserved + notice.
        assert ("ses_desk_ok", True) in oc_calls
        assert ("ses_desk_500", True) in oc_calls
        assert by_sid["ses_desk_ok"]["stop_ok"] is True
        assert by_sid["ses_desk_500"]["stop_ok"] is False
        assert "HTTP 500" in (by_sid["ses_desk_500"]["stop_error"] or "")
        srow = store.read("SELECT close_requested_by FROM sessions WHERE id = 'ses_desk_500'")[0]
        assert srow["close_requested_by"] == "job:oc-seat-cutoff"
        notice_500 = store.read("SELECT body FROM messages WHERE key = 'seat-cutoff:ses_desk_500'")[0]
        assert "stop_failed" in notice_500["body"] and "HTTP 500" in notice_500["body"]
    finally:
        store.close()
