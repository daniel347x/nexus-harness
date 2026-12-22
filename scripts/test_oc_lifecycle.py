"""LOCKED lifecycle rev 7: P3, P8, P10b, P13, P14, P16 and P17–P21.

These proofs use private production schemas, Room reads, Core writers and Mail.
Only engine HTTP, the cross-lane stop door and standing-seat launch are
substituted. The stop-door double calls the real Core mark_stopped writer; no
Core SQL or Room predicate is mocked.

Phase 2 runs this file red-first on the named base commit before the production
change, records that red result, and then implements the loop and config change.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import importlib
import json
import math
from pathlib import Path
import re
import sqlite3
import subprocess
from types import SimpleNamespace
from typing import Any

import pytest

import engine.room as room_module
from engine import identity
from engine.alloc import schema as alloc_schema
from engine.login import schema as login_schema
from engine.operations import schema as operations_schema
from engine.purge import schema as purge_schema
from engine.room import Room
from engine.state import StateRefused, messages, park_write_modules, sessions
from engine.state import process as process_state
from engine.state import schema as state_schema
from engine.store import Store, StoreError
from engine.supervision import schema as supervision_schema
from engine.warm import schema as warm_schema
import oc_backend
import oc_client
import oc_engine
import oc_optimizer
import oc_seat
import oc_standing
import seat_roles


@pytest.fixture(autouse=True)
def _offline_instruction_entries(monkeypatch):
    """Keep the native PUT leaf private beside the existing native-create fakes."""
    monkeypatch.setattr(oc_client, "oc_put_instruction_entry", lambda *a, **kw: (204, None))


NOW = 100_000.0
ENGINES = ("claude", "antigravity", "opencode")
ROLE_LIMITS = {
    "worker": 900, "helper": 900, "relay-leg": 900, "relay-auditor": 900,
    "desk-run": 900, "desk-explain": 900, "desk-grill": 900, "base": 900, "catch-up": 900,
    "seat": 900, "conductor": 10800, "conductor_fork": 10800,
    "manager": 10800, "manager_sub": 10800, "manager_fork": 10800,
    "standing": 10800,
}
ENGINE_LIMITS = {"claude": 10800}
ROOT = Path(__file__).resolve().parents[1]


def test_production_idle_config_covers_every_seat_role():
    """A declared role must not break ordinary lifecycle loading before any engine read."""
    lifecycle = importlib.import_module("oc_lifecycle")
    role_limits, engine_limits = lifecycle._limits()
    assert set(role_limits) == set(seat_roles.all_seat_roles()) | {"seat", "conductor_fork"}
    assert all(math.isfinite(value) and value > 0 for value in role_limits.values())
    assert engine_limits == ENGINE_LIMITS


@pytest.fixture
def lifecycle():
    # Deliberately no importorskip: missing lane code is the required red proof.
    return importlib.import_module("oc_lifecycle")


def _attest(tmp_path: Path, monkeypatch, unit: str = "oc-lifecycle") -> None:
    cgroup = tmp_path / "cgroup"
    cgroup.write_text(f"0::/system.slice/{unit}.service\n", encoding="utf-8")
    ns = tmp_path / "ns_cgroup"
    if not ns.is_symlink():
        ns.symlink_to(identity.INIT_CGROUP_NS)
    monkeypatch.setattr(identity, "DEFAULT_CGROUP_FILE", cgroup)
    monkeypatch.setattr(identity, "DEFAULT_NS_LINK", ns)
    for var in identity.SESSION_ENV_VARS:
        monkeypatch.delenv(var, raising=False)


def _toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return json.dumps(value)
    if isinstance(value, float):
        if math.isnan(value):
            return "nan"
        if math.isinf(value):
            return "inf" if value > 0 else "-inf"
    return str(value)


def _role_config(
    tmp_path: Path, monkeypatch, limits: dict[str, Any],
    engine_limits: dict[str, Any] | None = ENGINE_LIMITS,
    *, raw_engine_block: str | None = None,
) -> None:
    text = (ROOT / "config" / "seat_roles.toml").read_text(encoding="utf-8")
    section = "[lifecycle.idle_s]\n" + "".join(
        f"{role} = {_toml_value(value)}\n" for role, value in limits.items()
    )
    pattern = r"(?ms)^\[lifecycle\.idle_s\][^\n]*\n.*?(?=^\[|\Z)"
    text = re.sub(pattern, section + "\n", text) if re.search(pattern, text) else text + "\n" + section
    engine_pattern = r"(?ms)^\[lifecycle\.idle_s_engine\][^\n]*\n.*?(?=^\[|\Z)"
    text = re.sub(engine_pattern, "", text)
    if raw_engine_block is not None:
        text = text.rstrip() + "\n\n" + raw_engine_block.rstrip() + "\n"
    elif engine_limits is not None:
        engine_section = "[lifecycle.idle_s_engine]\n" + "".join(
            f"{engine} = {_toml_value(value)}\n" for engine, value in engine_limits.items()
        )
        text = text.rstrip() + "\n\n" + engine_section
    path = tmp_path / "seat_roles.toml"
    path.write_text(text, encoding="utf-8")
    monkeypatch.setattr(seat_roles, "SEAT_ROLES_PATH", path)


@pytest.fixture
def store(tmp_path, monkeypatch):
    _attest(tmp_path, monkeypatch)
    turns = tmp_path / "turns"
    turns.mkdir()
    monkeypatch.setattr(room_module, "CLAUDE_SESSIONS_DIR", turns)
    with Store.memory() as result:
        for schema in (
            state_schema, alloc_schema, login_schema, operations_schema,
            purge_schema, supervision_schema, warm_schema,
        ):
            schema.ensure(result)
        yield result


def _spawn_child() -> SimpleNamespace:
    proc = subprocess.Popen(["/bin/sleep", "300"])
    parsed = process_state._parse_stat(
        (Path("/proc") / str(proc.pid) / "stat").read_text(encoding="utf-8")
    )
    assert parsed is not None
    boot = process_state._read_boot_id(process_state.BOOT_ID_PATH)
    assert boot is not None
    return SimpleNamespace(process=proc, pid=proc.pid, pid_start=parsed[1], boot_id=boot)


@pytest.fixture
def child():
    """A real child supplies the I-9 witness; it is never the agent process."""
    handle = _spawn_child()
    try:
        yield handle
    finally:
        if handle.process.poll() is None:
            handle.process.terminate()
        handle.process.wait(timeout=5)


def _seed(
    store, sid: str, *, engine: str = "claude", role: str = "worker",
    activity: float = NOW - 901, started: float = NOW - 1000,
    live_state: str = "running", child=None, seat: str | None = None,
    started_by_job: str | None = None, act_stopped: bool = False,
    drained: bool = False,
) -> None:
    host = engine != "opencode"
    witness = (
        (child.pid, child.pid_start, child.boot_id)
        if child is not None and host else (None, None, None)
    )
    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO sessions (
                id, engine, role, generation, pid, pid_start, boot_id,
                holds_seat, seat, seat_number, covered_seq, close_on_done,
                started_at, started_by_job, program_kind,
                live_state, last_activity_at, stop_act_generation, drained_generation
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, ?, ?, 'freestanding', ?, ?, ?, ?)""",
            (
                sid, engine, role, 3 if host else None, *witness,
                int(seat is not None), seat, 1 if seat else None, started, started_by_job,
                live_state, activity, 3 if host and act_stopped else (0 if act_stopped else None),
                3 if host and drained else None,
            ),
        )
    if child is not None and engine == "claude":
        _claude_status(child, "idle")


def _claude_status(child, status: str) -> None:
    (room_module.CLAUDE_SESSIONS_DIR / f"{child.pid}.json").write_text(
        json.dumps({"pid": child.pid, "procStart": child.pid_start, "status": status}),
        encoding="utf-8",
    )


def _row(store, sid: str) -> dict[str, Any]:
    answer = Room(store).session(sid, live=False)
    assert answer["ok"], answer
    return answer["data"]


def _passed(store, sid: str, *, to: str | None = None, at: float = NOW - 4000) -> int:
    with store.write("state") as tx:
        row, _ = messages.insert_message(
            tx, key=f"proof-input:{sid}", kind="steer", sender="ses_proof_sender",
            to=to or sid, body="Please complete the assigned work.",
            delivery="steer", wake="now", now=at,
        )
        tx.execute(
            """UPDATE messages SET state = 'passed', passed_to = ?, passed_seq = 1,
                   passed_at = ?, generation = 3, claims = 1 WHERE id = ?""",
            (sid, at, row["id"]),
        )
        return int(row["id"])


@pytest.fixture
def external(store, monkeypatch):
    """Keep all state real while replacing HTTP and the L1 stop-door boundary."""
    state = SimpleNamespace(
        active={}, recent={}, active_calls=[], recent_calls=[], stops=[],
        before_stop=[], replacements=[], unreachable=False, stop_status="already_absent",
        stop_raises={},
    )

    def get(path: str, *args, **kwargs):
        assert path == "/api/session/active"
        state.active_calls.append(path)
        assert store._tx is None
        if state.unreachable:
            raise ConnectionError("The private OpenCode test server is unreachable.")
        return dict(state.active)

    def recent(sid: str, n: int = 20, **kwargs):
        assert n == 1
        assert store._tx is None
        state.recent_calls.append(sid)
        value = state.recent.get(sid, [])
        if isinstance(value, Exception):
            raise value
        return value

    def stop(sid: str, *, store=None, room=None, host=None, env=None, attested_actor=False, entry_point):
        assert store is not None and store._tx is None
        assert attested_actor is True
        assert entry_point in (
            "oc_lifecycle.rule_b", "oc_lifecycle.rule_c", "oc_engine.daily",
            "oc_optimizer.cmd_once_over", "claims._close_claims_session",
        )
        if sid in state.stop_raises:
            raise state.stop_raises[sid]
        state.before_stop.append(_row(store, sid))
        kind, name = identity.attested_unit(environ=env)
        assert kind == "job"
        with store.write(park_write_modules()) as tx:
            result = sessions.mark_stopped(
                tx, session=sid, cause="act", actor=f"job:{name}",
                attested_actor=True, env=env, now=NOW, entry_point=entry_point,
            )
        state.stops.append(sid)
        answer = {
            **result, "ok": True, "code": 0, "session": sid,
            "status": "stopped" if result["changed"] else "already_stopped",
            "stop_result": {"status": state.stop_status, "detail": "Private stop-door receipt."},
        }
        if state.stop_status in ("close_stuck", "scope_stop_failed", "not_known"):
            answer["desk_item"] = oc_seat.escalate_unsettled(
                sid,
                f"stop_{state.stop_status}",
                store=store,
                row=state.before_stop[-1],
                detail=answer["stop_result"],
                env=env,
                attested_actor=True,
            )
        return answer

    def replace(role, *, replace_holder=None, actor=None, **kwargs):
        assert store._tx is None
        state.replacements.append((role, replace_holder, actor))
        return {"ok": True, "session": "ses_replacement", "replaced": replace_holder}

    monkeypatch.setattr(oc_client, "oc_get", get)
    monkeypatch.setattr(oc_client, "oc_recent_messages", recent)
    monkeypatch.setattr(oc_seat, "stop_session", stop, raising=False)
    monkeypatch.setattr(oc_standing, "recover", replace)
    return state


def _pass(lifecycle, store, *, now: float = NOW):
    result = lifecycle.run_pass(store, env={}, now=now)
    assert result["code"] == 0, result
    return result


def _desk_items(store, key: str):
    return store.read(
        'SELECT sender, "to", kind, key, body FROM messages WHERE key = ?', (key,)
    )


def test_p3_wrong_stopped_mark_is_corrected_before_the_same_pass_stops_it_again(
    lifecycle, store, external, child,
):
    _seed(
        store, "cc-retry", child=child, live_state="stopped", act_stopped=True,
        activity=NOW - 10_801,
    )
    _pass(lifecycle, store)
    assert external.stops == ["cc-retry"]
    assert external.before_stop[0]["live_state"] == "running"
    assert external.before_stop[0]["ended_by_act"] is True
    assert _row(store, "cc-retry")["live_state"] == "stopped"
    assert _row(store, "cc-retry")["ended_by_act"] is True


def test_p3_gone_running_process_becomes_stopped_without_an_act(
    lifecycle, store, external, child,
):
    _seed(store, "cc-crash", child=child)
    child.process.terminate()
    child.process.wait(timeout=5)
    _pass(lifecycle, store)
    row = _row(store, "cc-crash")
    assert row["live_state"] == "stopped"
    assert row["ended_by_act"] is False
    assert external.stops == []


def test_phase_one_does_not_scan_drained_or_gone_stopped_history(
    lifecycle, store, external, child, monkeypatch,
):
    _seed(store, "cc-drained", child=child, live_state="stopped", act_stopped=True, drained=True)
    _seed(store, "cc-old-gone", child=child, live_state="stopped")
    calls = []
    original = lifecycle.read_process

    def read(*args, **kwargs):
        calls.append(args)
        return original(*args, **kwargs)

    monkeypatch.setattr(lifecycle, "read_process", read)
    _pass(lifecycle, store)
    assert calls == []
    assert external.stops == []
    assert _row(store, "cc-drained")["live_state"] == "stopped"
    assert _row(store, "cc-old-gone")["live_state"] == "stopped"


@pytest.mark.parametrize("engine", ("antigravity", "opencode"))
def test_p8_idle_worker_is_stopped_after_900_seconds(lifecycle, store, external, child, engine):
    sid = f"proof-idle-{engine}"
    _seed(store, sid, engine=engine, child=child, activity=NOW - 900)
    _pass(lifecycle, store)
    assert external.stops == [sid]
    assert _row(store, sid)["live_state"] == "stopped"


@pytest.mark.parametrize("engine, idle_limit", (("claude", 10800), ("antigravity", 900), ("opencode", 900)))
def test_catch_up_uses_worker_idle_policy_and_existing_engine_override(
    lifecycle, store, external, child, engine, idle_limit,
):
    """Catch-up follows the approved worker policy without changing Claude's override."""
    sid = f"proof-catch-up-{engine}"
    _seed(store, sid, engine=engine, role="catch-up", child=child, activity=NOW - idle_limit + 1)
    _pass(lifecycle, store)
    assert external.stops == []
    assert _row(store, sid)["live_state"] == "running"
    _pass(lifecycle, store, now=NOW + 1)
    assert external.stops == [sid]
    assert _row(store, sid)["live_state"] == "stopped"


def test_p13_claude_worker_stays_running_at_16_minutes_and_stops_past_three_hours_while_neon_stops_at_16_minutes(
    lifecycle, store, external, child,
):
    """P13 (rev 4): production config/seat_roles.toml gives Claude workers 3 h and Neon workers 15 min."""
    neon_child = _spawn_child()
    try:
        _seed(store, "cc-worker-16m", engine="claude", role="worker", child=child, activity=NOW - 960)
        _seed(
            store, "agy-worker-16m", engine="antigravity", role="worker",
            child=neon_child, activity=NOW - 960,
        )
        _pass(lifecycle, store, now=NOW)
        assert external.stops == ["agy-worker-16m"]
        assert _row(store, "agy-worker-16m")["live_state"] == "stopped"
        assert _row(store, "cc-worker-16m")["live_state"] == "running"

        neon_child.process.terminate()
        neon_child.process.wait(timeout=5)
        _pass(lifecycle, store, now=NOW + 9_841)
        assert external.stops == ["agy-worker-16m", "cc-worker-16m"]
        assert _row(store, "cc-worker-16m")["live_state"] == "stopped"
    finally:
        if neon_child.process.poll() is None:
            neon_child.process.terminate()
        neon_child.process.wait(timeout=5)


def test_p13_rule_c_uses_recorded_engine_fact_and_step_3_respects_engine_limit(
    lifecycle, store, external, child,
):
    """P13 (rev 4): engine override keys strictly on recorded sessions.engine and applies to Rule C step 3."""
    neon_child = _spawn_child()
    try:
        _seed(
            store, "ses_recorded_claude", engine="claude", role="worker",
            child=child, activity=NOW - 960,
        )
        _claude_status(child, "unrecognized")
        _seed(
            store, "cc-recorded-neon", engine="antigravity", role="worker",
            child=neon_child, activity=NOW - 960,
        )
        _pass(lifecycle, store, now=NOW)
        assert external.stops == ["cc-recorded-neon"]
        assert _row(store, "cc-recorded-neon")["live_state"] == "stopped"
        assert _row(store, "ses_recorded_claude")["live_state"] == "running"
        assert _desk_items(store, "lifecycle-unsettled:ses_recorded_claude:3:turn_not_known") == []

        neon_child.process.terminate()
        neon_child.process.wait(timeout=5)
        _pass(lifecycle, store, now=NOW + 9_840)
        assert external.stops == ["cc-recorded-neon"]
        assert _row(store, "ses_recorded_claude")["live_state"] == "running"
        rows = _desk_items(store, "lifecycle-unsettled:ses_recorded_claude:3:turn_not_known")
        assert len(rows) == 1
    finally:
        if neon_child.process.poll() is None:
            neon_child.process.terminate()
        neon_child.process.wait(timeout=5)


@pytest.mark.parametrize("engine", ENGINES)
def test_p8_conductor_keeps_three_hour_limit(lifecycle, store, external, child, engine):
    sid = f"proof-conductor-{engine}"
    _seed(store, sid, engine=engine, role="conductor", child=child, activity=NOW - 1800)
    _pass(lifecycle, store)
    assert external.stops == []
    assert _row(store, sid)["live_state"] == "running"
    _pass(lifecycle, store, now=NOW + 9000)
    assert external.stops == [sid]


@pytest.mark.parametrize(
    ("engine", "turn"), [("claude", "busy"), ("claude", "waiting"),
                         ("antigravity", "prompt open"), ("opencode", "active")],
)
def test_p8_engine_mid_turn_report_prevents_idle_stop(
    lifecycle, store, external, child, engine, turn,
):
    sid = f"proof-busy-{engine}"
    _seed(store, sid, engine=engine, child=child, activity=NOW - 11_000)
    if engine == "claude":
        _claude_status(child, turn)
    elif engine == "antigravity":
        _passed(store, sid)
    else:
        external.active[sid] = {}
    _pass(lifecycle, store)
    assert external.stops == []
    assert _row(store, sid)["live_state"] == "running"


def test_p8_unknown_turn_stays_running_and_files_one_keyed_desk_item(
    lifecycle, store, external, child,
):
    _seed(store, "cc-unknown-turn", child=child, activity=NOW - 10_800)
    _claude_status(child, "unrecognized")
    for _ in range(2):
        _pass(lifecycle, store)
    assert external.stops == []
    assert _row(store, "cc-unknown-turn")["live_state"] == "running"
    rows = _desk_items(store, "lifecycle-unsettled:cc-unknown-turn:3:turn_not_known")
    assert len(rows) == 1
    assert (rows[0]["sender"], rows[0]["to"], rows[0]["kind"]) == (
        "job:oc-lifecycle", "role:desk", "notice",
    )
    assert "cc-unknown-turn" in rows[0]["body"]
    assert str(child.pid) in rows[0]["body"]


def test_unknown_process_is_not_guessed_and_does_not_block_other_rows(
    lifecycle, store, external,
):
    _seed(store, "cc-unknown-process")
    _seed(store, "ses_other", engine="opencode")
    for _ in range(2):
        _pass(lifecycle, store)
    assert _row(store, "cc-unknown-process")["live_state"] == "running"
    assert external.stops == ["ses_other"]
    rows = _desk_items(store, "lifecycle-unsettled:cc-unknown-process:3:process_not_known")
    assert len(rows) == 1 and rows[0]["to"] == "role:desk" and rows[0]["kind"] == "notice"


def test_open_code_active_roster_corrects_stopped_mark_and_touches_activity(
    lifecycle, store, external,
):
    _seed(store, "ses_active", engine="opencode", live_state="stopped")
    external.active["ses_active"] = {}
    _pass(lifecycle, store)
    row = _row(store, "ses_active")
    assert row["live_state"] == "running"
    assert row["last_activity_at"] == NOW
    assert external.active_calls == ["/api/session/active"]
    assert external.recent_calls == []
    assert external.stops == []


def test_open_code_recent_message_is_the_only_non_active_activity_read(
    lifecycle, store, external,
):
    _seed(store, "ses_recent", engine="opencode")
    _seed(store, "ses_stopped", engine="opencode", live_state="stopped")
    external.recent["ses_recent"] = [{"info": {"time": {"created": int((NOW - 10) * 1000)}}}]
    _pass(lifecycle, store)
    assert external.recent_calls == ["ses_recent"]
    assert external.stops == []
    assert _row(store, "ses_recent")["last_activity_at"] == NOW - 10


def test_open_code_unreachable_skips_both_phases_but_not_the_other_engines(
    lifecycle, store, external, child,
):
    external.unreachable = True
    _seed(store, "ses_unreachable", engine="opencode")
    _seed(store, "cc-still-evaluated", child=child, activity=NOW - 10_801)
    for _ in range(2):
        _pass(lifecycle, store)
    assert external.recent_calls == []
    assert "ses_unreachable" not in external.stops
    assert "cc-still-evaluated" in external.stops
    date = datetime.fromtimestamp(NOW, timezone.utc).date().isoformat()
    rows = _desk_items(store, f"lifecycle-unsettled:opencode-server:{date}:unreachable")
    assert len(rows) == 1 and rows[0]["kind"] == "notice"
    assert _row(store, "ses_unreachable")["live_state"] == "running"


def test_open_code_404_marks_gone_without_calling_the_stop_door(
    lifecycle, store, external,
):
    _seed(store, "ses_deleted", engine="opencode")
    external.recent["ses_deleted"] = oc_client.OpenCodeError(404, "not found", "Session was deleted.")
    _pass(lifecycle, store)
    assert _row(store, "ses_deleted")["live_state"] == "stopped"
    assert external.stops == []


@pytest.mark.parametrize("status", ("close_stuck", "scope_stop_failed", "not_known"))
def test_unsettled_stop_is_keyed_once_and_the_pass_continues(
    lifecycle, store, external, child, status,
):
    _seed(store, "cc-unsettled-stop", child=child, activity=NOW - 10_801)
    _seed(store, "ses_next_row", engine="opencode")
    external.stop_status = status
    for _ in range(2):
        _pass(lifecycle, store)
    assert "cc-unsettled-stop" in external.stops and "ses_next_row" in external.stops
    assert _row(store, "cc-unsettled-stop")["live_state"] == "stopped"
    assert _row(store, "cc-unsettled-stop")["ended_by_act"] is True
    rows = _desk_items(store, f"lifecycle-unsettled:cc-unsettled-stop:3:stop_{status}")
    assert len(rows) == 1 and rows[0]["kind"] == "notice" and rows[0]["to"] == "role:desk"
    assert str(child.pid) in rows[0]["body"] and status in rows[0]["body"]


def test_warm_base_inside_retention_is_not_evicted(lifecycle, store, external):
    _seed(store, "ses_warm", engine="opencode", role="base")
    with store.write("warm") as tx:
        tx.execute(
            """INSERT INTO warm_bases(session, max_age, until, set_by)
               VALUES ('ses_warm', 3600, ?, 'ses_proof_setter')""",
            (NOW + 3600,),
        )
    _pass(lifecycle, store)
    assert external.stops == [] and external.recent_calls == []
    assert _row(store, "ses_warm")["live_state"] == "running"


@pytest.mark.parametrize("role", ("worker", "helper", "seat", "standing", "catch-up"))
def test_positive_idle_limit_below_3600_is_honored(
    lifecycle, store, external, tmp_path, monkeypatch, role,
):
    limits = {**ROLE_LIMITS, role: 1}
    _role_config(tmp_path, monkeypatch, limits)
    _seed(store, "ses_small_limit", engine="opencode", role=role, activity=NOW - 1)
    _pass(lifecycle, store)
    assert external.stops == ["ses_small_limit"]


@pytest.mark.parametrize("broken", ("missing", "zero", "negative"))
@pytest.mark.parametrize("role", ("helper", "catch-up"))
def test_bad_role_configuration_refuses_the_whole_pass_before_any_engine_read(
    lifecycle, store, external, tmp_path, monkeypatch, broken, role,
):
    limits = dict(ROLE_LIMITS)
    if broken == "missing":
        del limits[role]
    else:
        limits[role] = 0 if broken == "zero" else -1
    _role_config(tmp_path, monkeypatch, limits)
    _seed(store, "ses_bad_config", engine="opencode")
    with pytest.raises(seat_roles.InvalidSeatRolesConfig, match=rf"\[lifecycle\.idle_s\]\.{re.escape(role)} "):
        lifecycle.run_pass(store, env={}, now=NOW)
    assert external.active_calls == [] and external.stops == []
    assert _row(store, "ses_bad_config")["live_state"] == "running"


def test_p13_empty_engine_override_table_falls_back_to_role_limit(
    lifecycle, store, external, child, tmp_path, monkeypatch,
):
    """P13 (rev 4): an empty [lifecycle.idle_s_engine] table is valid and falls back to [lifecycle.idle_s]."""
    _role_config(tmp_path, monkeypatch, ROLE_LIMITS, engine_limits={})
    _seed(store, "cc-empty-override", engine="claude", role="worker", child=child, activity=NOW - 960)
    _pass(lifecycle, store)
    assert external.stops == ["cc-empty-override"]


def test_p13_small_engine_override_has_no_3600_second_floor(
    lifecycle, store, external, child, tmp_path, monkeypatch,
):
    """P13 (rev 4): positive values in [lifecycle.idle_s_engine] below 3600 s are honored."""
    _role_config(tmp_path, monkeypatch, ROLE_LIMITS, engine_limits={"claude": 1})
    _seed(store, "cc-small-override", engine="claude", role="conductor", child=child, activity=NOW - 1)
    _pass(lifecycle, store)
    assert external.stops == ["cc-small-override"]


@pytest.mark.parametrize(
    ("case", "engine_limits", "raw_engine_block"),
    [
        ("missing_table", None, None),
        ("non_table", None, "[lifecycle]\nidle_s_engine = 10800\n"),
        ("unknown_engine", {"neon": 10800}, None),
        ("zero", {"claude": 0}, None),
        ("negative", {"claude": -1}, None),
        ("bool", {"claude": True}, None),
        ("string", {"claude": "10800"}, None),
        ("inf", {"claude": float("inf")}, None),
        ("nan", {"claude": float("nan")}, None),
    ],
)
def test_p13_bad_engine_override_configuration_refuses_the_whole_pass_before_any_engine_read(
    lifecycle, store, external, tmp_path, monkeypatch, case, engine_limits, raw_engine_block,
):
    """P13 (rev 4): [lifecycle.idle_s_engine] is read fail-closed beside [lifecycle.idle_s]."""
    _role_config(
        tmp_path, monkeypatch, ROLE_LIMITS,
        engine_limits=engine_limits, raw_engine_block=raw_engine_block,
    )
    _seed(store, "ses_bad_engine_config", engine="opencode")
    with pytest.raises(seat_roles.InvalidSeatRolesConfig):
        lifecycle.run_pass(store, env={}, now=NOW)
    assert external.active_calls == [] and external.stops == []
    assert _row(store, "ses_bad_engine_config")["live_state"] == "running"


def test_p8_cohort_a_replaces_through_the_standing_owner_and_sends_notice(
    lifecycle, store, external,
):
    _seed(
        store, "ses_stuck_inbox", engine="opencode", role="standing",
        seat="role:inbox", activity=NOW,
    )
    _passed(store, "ses_stuck_inbox", to="role:inbox", at=NOW - 3601)
    with store.write("supervision") as tx:
        tx.execute(
            """INSERT INTO session_supervision(
                session, deadline_n, deadline_id, base_gone_id, auto_resume_on_mail, last_checkin_at
            ) VALUES ('ses_stuck_inbox', 0, NULL, NULL, 0, ?)""",
            (NOW - 3601,),
        )
    _pass(lifecycle, store)
    assert external.replacements == [("inbox", "ses_stuck_inbox", "job:oc-lifecycle")]
    assert external.stops == []  # The replacement owner owns the outgoing hand-over.
    rows = _desk_items(store, "seat-cutoff:ses_stuck_inbox")
    assert len(rows) == 1 and rows[0]["to"] == "role:primary" and rows[0]["kind"] == "notice"


def test_p8_cohort_b_stops_an_unseated_desk_run_at_the_existing_hour_cutoff(
    lifecycle, store, external,
):
    _seed(
        store, "ses_desk_run", engine="opencode", role="desk-run",
        activity=NOW, started=NOW - 3600,
    )
    _pass(lifecycle, store)
    assert external.stops == ["ses_desk_run"]
    rows = _desk_items(store, "seat-cutoff:ses_desk_run")
    assert len(rows) == 1 and rows[0]["to"] == "role:primary" and rows[0]["kind"] == "notice"


def test_lifecycle_unit_replaces_both_old_timers_without_installing_anything():
    unit_dir = ROOT / "scripts" / "systemd"
    service = (unit_dir / "oc-lifecycle.service").read_text(encoding="utf-8")
    timer = (unit_dir / "oc-lifecycle.timer").read_text(encoding="utf-8")
    assert "Type=oneshot" in service
    assert 'ExecStart=/bin/bash "@OC_SH@" lifecycle run' in service
    assert "ExecStopPost=" in service and "engine stopped" in service
    assert "OnBootSec=5min" in timer and "OnUnitActiveSec=5min" in timer
    assert "Unit=oc-lifecycle.service" in timer
    assert "oc-lifecycle.service" in oc_engine.UNITS
    assert "oc-lifecycle.timer" in oc_engine.UNITS
    for old in ("oc-park", "oc-seat-cutoff"):
        assert not (unit_dir / f"{old}.service").exists()
        assert not (unit_dir / f"{old}.timer").exists()
        assert f"{old}.service" not in oc_engine.UNITS
        assert f"{old}.timer" not in oc_engine.UNITS
    assert not (ROOT / "scripts" / "oc_park.py").exists()
    assert not hasattr(oc_engine, "seat_cutoff")


def test_p10b_daily_cutoff_uses_the_stop_door_and_keeps_its_notice_and_next_start(
    store, external, tmp_path, monkeypatch,
):
    _attest(tmp_path, monkeypatch, "oc-engine-daily")
    _seed(
        store, "ses_daily_old", engine="opencode", activity=NOW,
        started=NOW - 3600, started_by_job="job:oc-engine-daily",
    )
    starts = []
    result = oc_engine.daily(
        now=NOW, direct=True, store=store, env={}, run_root=tmp_path / "daily",
        start_seat=lambda **kwargs: starts.append(kwargs) or {"session": "ses_daily_next", "message_id": 1},
    )
    assert result["code"] == 0 and result["session"] == "ses_daily_next"
    assert len(starts) == 1 and external.stops == ["ses_daily_old"]
    assert _row(store, "ses_daily_old")["live_state"] == "stopped"
    rows = _desk_items(store, "daily-cutoff:ses_daily_old")
    assert len(rows) == 1
    assert (rows[0]["sender"], rows[0]["to"]) == ("job:oc-engine-daily", "role:primary")


def test_p10b_optimizer_cutoff_uses_the_stop_door_and_keeps_its_notice(
    store, external, tmp_path, monkeypatch,
):
    _attest(tmp_path, monkeypatch, "oc-optimizer")
    _seed(
        store, "ses_optimizer_old", engine="opencode", activity=NOW,
        started=NOW - 3600, started_by_job="job:oc-optimizer",
    )
    assert oc_optimizer.cmd_once_over(store=store, env={}, now=NOW) == 0
    assert external.stops == ["ses_optimizer_old"]
    assert _row(store, "ses_optimizer_old")["live_state"] == "stopped"
    rows = _desk_items(store, "optimizer-timed-out:ses_optimizer_old")
    assert len(rows) == 1
    assert (rows[0]["sender"], rows[0]["to"]) == ("job:oc-optimizer", "role:primary")


def test_p10b_claims_timeout_keeps_domain_state_and_releases_only_when_gone(
    store, external, child, tmp_path, monkeypatch, capsys,
):
    from memory import claims, store as memory_store
    from memory.claims_store import ClaimsStore

    _attest(tmp_path, monkeypatch, "oc-mem-claims")
    now = datetime(2026, 12, 15, 14, 35, tzinfo=timezone.utc)
    monkeypatch.setattr(claims, "_now", lambda: now)
    cfg = {
        "index_path": str(tmp_path / "index.sqlite3"),
        "cache_dir": str(tmp_path / "cache"),
        "state_dir": str(tmp_path / "state"),
        "claims_db_path": str(tmp_path / "state" / "claims.sqlite3"),
        "nexus_data": str(tmp_path / "nexus-data"),
        "engine_store_path": str(tmp_path / "unused-engine.sqlite3"),
        "company_pattern": "",
        "workflowy": {"working_parent": "[ap:WORK01]"},
        "seats": {"claim_writer": {"model": "claude-opus-5-5", "effort": "high", "row": "MGR_TOOL"}},
    }
    run = "CW-20261215-133000"
    _seed(
        store, "cc-claims-old", child=child, activity=now.timestamp(),
        started=now.timestamp() - 3900, started_by_job="job:oc-mem-claims",
    )
    with ClaimsStore.from_config(cfg) as cs:
        cs.create_run(
            run, state="running", started_at_ms=int((now.timestamp() - 3900) * 1000),
            session_id="cc-claims-old",
            summary={
                "since": int((now - timedelta(days=1)).timestamp() * 1000),
                "until": int((now.timestamp() - 3900) * 1000),
            },
        )
    db = memory_store.open_index(tmp_path / "index.sqlite3")
    args = SimpleNamespace(store=db, since=None, no_wait=False, json=True)
    dispatches = []
    kwargs = dict(
        store_handle=store, room=Room(store), env={},
        dispatch=lambda **kw: dispatches.append(kw) or {"session": "cc-claims-next"},
        check_policy=lambda **kw: None, resolve_backend=lambda ref: "claude",
        ingest_fn=lambda levels: None,
    )
    try:
        assert claims.cmd_claims_run(args, cfg, **kwargs) == 0
        assert json.loads(capsys.readouterr().out)["timed_out"] is True
        assert external.stops == ["cc-claims-old"] and dispatches == []
        with ClaimsStore.from_config(cfg) as cs:
            row = cs.get_run(run)
            assert row["state"] == "timed_out" and row["finished_at_ms"] is None
        assert len(_desk_items(store, f"claims-timed-out:{run}")) == 1

        # An optimistic stopped mark is not a host-process drain receipt.
        assert claims.cmd_claims_run(args, cfg, **kwargs) == 0
        assert json.loads(capsys.readouterr().out)["held"] is True
        with ClaimsStore.from_config(cfg) as cs:
            assert cs.get_run(run)["finished_at_ms"] is None
        assert dispatches == []
        assert len(_desk_items(store, f"claims-held:{run}")) == 1

        child.process.terminate()
        child.process.wait(timeout=5)
        # Stop just after the release, before unrelated digest or birth work.
        class AfterRelease(BaseException):
            """A test-only boundary, not a claims failure or a birth request."""

            pass

        def after_release(levels):
            raise AfterRelease

        kwargs["ingest_fn"] = after_release
        with pytest.raises(AfterRelease):
            claims.cmd_claims_run(args, cfg, **kwargs)
        with ClaimsStore.from_config(cfg) as cs:
            row = cs.get_run(run)
            assert row["state"] == "timed_out"
            assert row["finished_at_ms"] == int(now.timestamp() * 1000)
    finally:
        db.close()


def _assert_oc_seat_body_shape(
    body: str, *, sid: str, generation: Any, reason: str, expected_facts: dict[str, Any],
) -> None:
    lines = body.splitlines()
    assert len(lines) == 4, body
    assert lines[0] == f"Session {sid}, generation {generation}: {reason}."
    assert lines[1].startswith("Recorded facts: ")
    facts = json.loads(lines[1][len("Recorded facts: "):])
    assert set(facts) == {
        "engine", "role", "program", "seat", "pid", "pid_start", "boot_id", "run_scope",
    }
    for key, value in expected_facts.items():
        assert facts[key] == value
    assert lines[2].startswith("Exact failure: ")
    assert lines[3] == (
        "Available actions: inspect physically; stop any live stray first "
        "(oc.sh seat close <S>), then settle if stopped and gone "
        "(oc.sh lifecycle handle <S> --settle --reason-file F) or keep if unsafe to close "
        "(oc.sh lifecycle handle <S> --keep --reason-file F); or resume by hand, purge, or replace the holder."
    )


def test_j4_01_loop_uses_oc_seat_escalate_unsettled_with_no_second_helper(
    lifecycle, store, external, child, monkeypatch,
):
    """J4-01 (§5.6): oc_lifecycle has no second escalate_unsettled helper and emits oc_seat's body shape."""
    assert not hasattr(lifecycle, "escalate_unsettled")

    calls: list[dict[str, Any]] = []
    real_escalate = oc_seat.escalate_unsettled

    def spy_escalate(sid, reason, **kwargs):
        calls.append({"sid": sid, "reason": reason, "attested_actor": kwargs.get("attested_actor")})
        return real_escalate(sid, reason, **kwargs)

    monkeypatch.setattr(oc_seat, "escalate_unsettled", spy_escalate)

    _seed(store, "cc-j4-turn", child=child, activity=NOW - 10_800)
    _claude_status(child, "unrecognized")
    _seed(store, "cc-j4-proc")
    external.unreachable = True

    ledger = _pass(lifecycle, store)
    utc_date = datetime.fromtimestamp(NOW, timezone.utc).date().isoformat()
    expected_keys = {
        "lifecycle-unsettled:cc-j4-turn:3:turn_not_known",
        "lifecycle-unsettled:cc-j4-proc:3:process_not_known",
        f"lifecycle-unsettled:opencode-server:{utc_date}:unreachable",
    }
    assert set(ledger["desk"]) == expected_keys
    assert {(c["sid"], c["reason"], c["attested_actor"]) for c in calls} == {
        ("cc-j4-turn", "turn_not_known", True),
        ("cc-j4-proc", "process_not_known", True),
        ("opencode-server", "unreachable", True),
    }

    turn_rows = _desk_items(store, "lifecycle-unsettled:cc-j4-turn:3:turn_not_known")
    assert len(turn_rows) == 1
    assert (turn_rows[0]["sender"], turn_rows[0]["to"], turn_rows[0]["kind"]) == (
        "job:oc-lifecycle", "role:desk", "notice",
    )
    _assert_oc_seat_body_shape(
        turn_rows[0]["body"],
        sid="cc-j4-turn",
        generation=3,
        reason="turn_not_known",
        expected_facts={
            "engine": "claude",
            "role": "worker",
            "pid": child.pid,
            "pid_start": child.pid_start,
            "boot_id": child.boot_id,
        },
    )

    proc_rows = _desk_items(store, "lifecycle-unsettled:cc-j4-proc:3:process_not_known")
    assert len(proc_rows) == 1
    assert (proc_rows[0]["sender"], proc_rows[0]["to"], proc_rows[0]["kind"]) == (
        "job:oc-lifecycle", "role:desk", "notice",
    )
    _assert_oc_seat_body_shape(
        proc_rows[0]["body"],
        sid="cc-j4-proc",
        generation=3,
        reason="process_not_known",
        expected_facts={"engine": "claude", "role": "worker", "pid": None},
    )

    server_rows = _desk_items(store, f"lifecycle-unsettled:opencode-server:{utc_date}:unreachable")
    assert len(server_rows) == 1
    assert (server_rows[0]["sender"], server_rows[0]["to"], server_rows[0]["kind"]) == (
        "job:oc-lifecycle", "role:desk", "notice",
    )
    _assert_oc_seat_body_shape(
        server_rows[0]["body"],
        sid="opencode-server",
        generation=utc_date,
        reason="unreachable",
        expected_facts={"engine": "opencode", "pid": None},
    )


@pytest.mark.parametrize(
    ("failing_sid", "engine", "expected_gen", "exc_factory", "expected_type", "expected_msg", "expected_fault_code"),
    [
        (
            "cc-host-down",
            "claude",
            3,
            lambda: oc_backend.SeatError(
                "❌ no Claude host at /tmp/host.sock (ConnectionRefusedError).",
                oc_backend.EXIT_NO_HOST,
            ),
            "SeatError",
            "no Claude host at /tmp/host.sock (ConnectionRefusedError)",
            "host_unreachable",
        ),
        (
            "ses_abort_502",
            "opencode",
            None,
            lambda: RuntimeError("OpenCode engine stop failed for ses_abort_502 (HTTP 502): bad gateway"),
            "RuntimeError",
            "HTTP 502): bad gateway",
            "RuntimeError",
        ),
        (
            "cc-bad-reply",
            "claude",
            3,
            lambda: oc_seat.EngineStopFailed(
                "claude engine stop failed for cc-bad-reply (status='unexpected')",
                status="unexpected",
                code="malformed_close_reply",
            ),
            "EngineStopFailed",
            "status='unexpected'",
            "malformed_close_reply",
        ),
    ],
)
def test_j4_02_stop_door_raise_files_stop_not_known_and_continues_to_next_row(
    lifecycle, store, external, child, failing_sid, engine, expected_gen, exc_factory, expected_type, expected_msg,
    expected_fault_code,
):
    """J4-02 (§3.3): a stop-door raise is isolated per row, files one stop_not_known item, and continues."""
    _seed(
        store,
        failing_sid,
        engine=engine,
        child=child if engine != "opencode" else None,
        activity=NOW - 10_801,
    )
    _seed(store, "ses_next_after_raise", engine="opencode", activity=NOW - 901)
    external.stop_raises[failing_sid] = exc_factory()

    key = f"lifecycle-unsettled:{failing_sid}:{expected_gen}:stop_not_known:{expected_fault_code}"
    for _ in range(2):
        ledger = _pass(lifecycle, store)
        assert key in ledger["desk"]

    assert external.stops == ["ses_next_after_raise"]
    assert _row(store, "ses_next_after_raise")["live_state"] == "stopped"

    rows = _desk_items(store, key)
    assert len(rows) == 1
    assert (rows[0]["sender"], rows[0]["to"], rows[0]["kind"]) == (
        "job:oc-lifecycle", "role:desk", "notice",
    )
    _assert_oc_seat_body_shape(
        rows[0]["body"],
        sid=failing_sid,
        generation=expected_gen,
        reason="stop_not_known",
        expected_facts={
            "engine": engine,
            "role": "worker",
            **({"pid": child.pid, "pid_start": child.pid_start, "boot_id": child.boot_id} if engine != "opencode" else {}),
        },
    )
    assert expected_type in rows[0]["body"]
    assert expected_msg in rows[0]["body"]


def test_j4_02_real_stop_session_opencode_non_2xx_isolates_row_and_stops_next(
    lifecycle, store, monkeypatch,
):
    """J4-02 end-to-end through the real oc_seat.stop_session and oc_seat.escalate_unsettled."""
    _seed(store, "ses_oc_fail", engine="opencode", activity=NOW - 901)
    _seed(store, "ses_oc_ok", engine="opencode", activity=NOW - 901)
    interrupted: list[str] = []

    monkeypatch.setattr(oc_client, "oc_get", lambda path, *a, **kw: {})
    monkeypatch.setattr(oc_client, "oc_recent_messages", lambda sid, n=1, **kw: [])

    def fake_interrupt(sid: str):
        interrupted.append(sid)
        if sid == "ses_oc_fail":
            return (502, "bad gateway")
        return (200, {"interrupted": False})

    monkeypatch.setattr(oc_client, "oc_interrupt", fake_interrupt)

    ledger = _pass(lifecycle, store)
    assert interrupted == ["ses_oc_fail", "ses_oc_ok"]
    assert [item["session"] for item in ledger["stopped"]] == ["ses_oc_ok"]
    assert _row(store, "ses_oc_ok")["live_state"] == "stopped"

    key = "lifecycle-unsettled:ses_oc_fail:None:stop_not_known:RuntimeError"
    assert key in ledger["desk"]
    rows = _desk_items(store, key)
    assert len(rows) == 1
    assert (rows[0]["sender"], rows[0]["to"], rows[0]["kind"]) == (
        "job:oc-lifecycle", "role:desk", "notice",
    )
    _assert_oc_seat_body_shape(
        rows[0]["body"],
        sid="ses_oc_fail",
        generation=None,
        reason="stop_not_known",
        expected_facts={"engine": "opencode", "role": "worker"},
    )
    assert "RuntimeError" in rows[0]["body"]
    assert "HTTP 502" in rows[0]["body"]


@pytest.mark.parametrize(
    ("exc_factory", "expected_exc"),
    [
        (lambda: StoreError("database is locked"), StoreError),
        (lambda: sqlite3.OperationalError("database is locked"), sqlite3.OperationalError),
        (lambda: StateRefused("store_read_error", "Room read failed"), StateRefused),
        (lambda: seat_roles.InvalidSeatRolesConfig("bad config"), seat_roles.InvalidSeatRolesConfig),
        (
            lambda: oc_backend.SeatError(
                "❌ unknown_coverage: Room read failed", oc_backend.EXIT_ERROR, code="unknown_coverage",
            ),
            StoreError,
        ),
    ],
)
def test_j4_02_store_and_config_failures_from_stop_door_stay_fatal(
    lifecycle, store, external, child, exc_factory, expected_exc,
):
    """J4-02 (§3.5): store and configuration failures during stop_session abort the pass fatally."""
    _seed(store, "cc-fatal-stop", child=child, activity=NOW - 10_801)
    _seed(store, "ses_never_reached", engine="opencode", activity=NOW - 901)
    external.stop_raises["cc-fatal-stop"] = exc_factory()

    with pytest.raises(expected_exc):
        lifecycle.run_pass(store, env={}, now=NOW)

    assert external.stops == []
    assert _row(store, "ses_never_reached")["live_state"] == "running"
    assert _desk_items(store, "lifecycle-unsettled:cc-fatal-stop:3:stop_not_known") == []


def _p14_purge_state(store, sid, engine, state):
    with store.write("purge") as tx:
        tx.execute(
            "INSERT INTO purges(target, engine, state, members_json) VALUES (?, ?, ?, '[]')",
            (sid, engine, state),
        )


@pytest.mark.parametrize("engine", ("claude", "antigravity"))
def test_p14a_purged_act_stopped_undrained_rows_are_excluded(store, engine):
    _seed(store, "legacy-purged", engine=engine, live_state="stopped", act_stopped=True)
    _p14_purge_state(store, "legacy-purged", engine, "purged")
    answer = Room.over(store).stopped_undrained_sessions(engine)
    assert answer["ok"], answer
    assert answer["items"] == []


def test_p14a_purged_cohort_has_no_probes_escalations_or_desk_writes(
    lifecycle, store, external, monkeypatch,
):
    for engine in ("claude", "antigravity"):
        sid = f"purged-{engine}"
        _seed(store, sid, engine=engine, live_state="stopped", act_stopped=True)
        _p14_purge_state(store, sid, engine, "purged")
    probes, escalations = [], []
    real_read, real_escalate = lifecycle.read_process, oc_seat.escalate_unsettled

    def read(*args, **kwargs):
        probes.append(args)
        return real_read(*args, **kwargs)

    def escalate(*args, **kwargs):
        escalations.append(args)
        return real_escalate(*args, **kwargs)

    monkeypatch.setattr(lifecycle, "read_process", read)
    monkeypatch.setattr(oc_seat, "escalate_unsettled", escalate)
    result = _pass(lifecycle, store)
    assert probes == [] and escalations == []
    assert result["desk"] == []
    assert store.read("SELECT COUNT(*) FROM messages")[0][0] == 0


@pytest.mark.parametrize("engine", ("claude", "antigravity"))
def test_p14b_recorded_purge_fact_preserves_pending_and_new_unknown_processes(
    lifecycle, store, external, monkeypatch, engine,
):
    current_boot = process_state._read_boot_id(process_state.BOOT_ID_PATH)
    assert current_boot is not None
    with store.write("state") as tx:
        tx.execute("INSERT INTO cutover(id, boot_id, recorded_at) VALUES (1, 'boot-old', ?)", (NOW - 1000,))
    for sid in ("old-purged", "old-pending", "new-stopped", "new-running"):
        _seed(
            store, sid, engine=engine, activity=NOW,
            live_state="running" if sid == "new-running" else "stopped",
            act_stopped=sid != "new-running",
        )
    with store.write("state") as tx:
        tx.execute("UPDATE sessions SET boot_id = ? WHERE id LIKE 'new-%'", (current_boot,))
    _p14_purge_state(store, "old-purged", engine, "purged")
    _p14_purge_state(store, "old-pending", engine, "pending")
    answer = Room.over(store).stopped_undrained_sessions(engine)
    assert answer["ok"], answer
    assert {row["id"]: row["purge_state"] for row in answer["items"]} == {
        "old-pending": "pending", "new-stopped": None,
    }
    probes = []
    real_read = lifecycle.read_process

    def read(*args, **kwargs):
        probes.append(args)
        result = real_read(*args, **kwargs)
        assert result == "not known"
        return result

    monkeypatch.setattr(lifecycle, "read_process", read)
    first = _pass(lifecycle, store)
    keys = {
        f"lifecycle-unsettled:{sid}:3:process_not_known"
        for sid in ("old-pending", "new-stopped", "new-running")
    }
    assert set(first["desk"]) == keys
    assert len(probes) == 3
    assert {row["key"] for row in store.read("SELECT key FROM messages")} == keys
    assert all(row["kind"] == "notice" for row in store.read("SELECT kind FROM messages"))
    with store.write("purge") as tx:
        tx.execute("UPDATE purges SET state = 'purged' WHERE target = 'old-pending'")
    second_answer = Room.over(store).stopped_undrained_sessions(engine)
    assert {row["id"] for row in second_answer["items"]} == {"new-stopped"}
    probes.clear()
    second = _pass(lifecycle, store)
    assert set(second["desk"]) == keys - {"lifecycle-unsettled:old-pending:3:process_not_known"}
    assert len(probes) == 2
    assert store.read("SELECT COUNT(*) FROM messages")[0][0] == 3
    assert all(_row(store, sid)["live_state"] == state for sid, state in (
        ("old-pending", "stopped"), ("new-stopped", "stopped"), ("new-running", "running"),
    ))


def test_p14c_missing_purge_schema_is_unknown_coverage():
    with Store.memory() as private:
        state_schema.ensure(private)
        answer = Room.over(private).stopped_undrained_sessions("antigravity")
        assert answer["ok"] is False
        assert answer["code"] == "unknown_coverage"


def test_p14c_actual_reader_sql_uses_both_indexes_without_scan_or_sort(store, monkeypatch):
    room = Room.over(store)
    statements = []
    real_read = room._sql_read

    def read(sql, params=(), **kwargs):
        statements.append((sql, params))
        return real_read(sql, params, **kwargs)

    monkeypatch.setattr(room, "_sql_read", read)
    assert room.stopped_undrained_sessions("antigravity")["ok"]
    sql, params = statements[-1]
    plan = " ".join(str(row["detail"]) for row in store.read("EXPLAIN QUERY PLAN " + sql, params))
    assert "idx_sessions_stopped_undrained" in plan
    assert "sqlite_autoindex_purges_1" in plan
    assert "LEFT-JOIN" in plan
    assert "SCAN" not in plan and "TEMP B-TREE" not in plan


@pytest.mark.parametrize("unit", ("oc-lifecycle", "oc-session-recover"))
def test_p16_attested_escalation_is_a_notice_recordable_by_the_real_desk(
    tmp_path, monkeypatch, unit,
):
    from test_desk_closed_sender_ruling import (
        _draft_payload, _open_world, _patch_opencode_sessions, _start_run,
    )

    _attest(tmp_path, monkeypatch, unit)
    store, room, desk, _cfg = _open_world(tmp_path)
    try:
        warm_schema.ensure(store)
        _patch_opencode_sessions(monkeypatch)
        row = room.session("ses_asker_open", live=False)["data"]
        key = oc_seat.escalate_unsettled(
            row["id"], "snapshot_missing", store=store, row=row,
            env={}, attested_actor=True,
        )
        message = dict(store.read("SELECT * FROM messages WHERE key = ?", (key,))[0])
        assert (message["kind"], message["sender"], message["to"]) == (
            "notice", f"job:{unit}", "role:desk",
        )
        # Seed the Desk's already-passed intake before invoking its real run and ruling owners.
        with store.write("state") as tx:
            tx.execute(
                "UPDATE messages SET state='passed', passed_to='ses_desk', passed_seq=1, claims=1 WHERE id=?",
                (message["id"],),
            )
        run = "DK-20261221-000016"
        worker = _start_run(desk, run, [message["id"]])
        payload = _draft_payload(root_message_id=message["id"], program=None)
        ruling, sent, created = desk.commit_ruling(
            run, message["id"], payload, deliver="recorded",
            caller=worker, env={"OPENCODE_SESSION_ID": worker}, now=310.0,
        )
        assert created and sent is None
        retry, retry_sent, retry_created = desk.commit_ruling(
            run, message["id"], payload, deliver="recorded",
            caller=worker, env={"OPENCODE_SESSION_ID": worker}, now=311.0,
        )
        assert not retry_created and retry_sent is None
        assert retry["id"] == ruling["id"]
    finally:
        store.close()


def test_p16_session_escalation_remains_an_answerable_ask(tmp_path, monkeypatch):
    from test_desk_closed_sender_ruling import (
        _draft_payload, _open_world, _patch_opencode_sessions, _start_run,
    )

    store, room, desk, _cfg = _open_world(tmp_path)
    try:
        warm_schema.ensure(store)
        _patch_opencode_sessions(monkeypatch)
        row = room.session("ses_asker_open", live=False)["data"]
        key = oc_seat.escalate_unsettled(
            row["id"], "snapshot_missing", store=store, row=row,
            env={"OPENCODE_SESSION_ID": row["id"]},
        )
        message = dict(store.read("SELECT * FROM messages WHERE key = ?", (key,))[0])
        assert (message["kind"], message["sender"]) == ("ask", row["id"])
        with store.write("state") as tx:
            tx.execute(
                "UPDATE messages SET state='passed', passed_to='ses_desk', passed_seq=1, claims=1 WHERE id=?",
                (message["id"],),
            )
        run = "DK-20261221-000017"
        worker = _start_run(desk, run, [message["id"]])
        _ruling, sent, created = desk.commit_ruling(
            run, message["id"], _draft_payload(root_message_id=message["id"], program=None),
            deliver="answer", caller=worker, env={"OPENCODE_SESSION_ID": worker}, now=310.0,
        )
        assert created and sent["kind"] == "answer"
        assert sent["to"] == row["id"] and sent["reply_to"] == message["id"]
    finally:
        store.close()


@pytest.mark.parametrize("sender", ("job:oc-lifecycle", "job:oc-session-recover", "ses_asker_open"))
def test_p16_historical_non_session_ask_records_but_unanswered_session_ask_does_not(
    tmp_path, monkeypatch, sender,
):
    from test_desk_closed_sender_ruling import (
        _draft_payload, _insert_passed_message, _open_world, _patch_opencode_sessions, _start_run,
    )

    store, _room, desk, _cfg = _open_world(tmp_path)
    try:
        _patch_opencode_sessions(monkeypatch)
        mid = _insert_passed_message(
            store, key="historical-lifecycle-ask", kind="ask", sender=sender,
            to="role:desk", passed_to="ses_desk", passed_seq=1,
        )
        run = "DK-20261221-000018"
        worker = _start_run(desk, run, [mid])
        kwargs = dict(
            deliver="recorded", caller=worker, env={"OPENCODE_SESSION_ID": worker}, now=310.0,
        )
        payload = _draft_payload(root_message_id=mid, program=None)
        if sender == "ses_asker_open":
            with pytest.raises(StateRefused) as error:
                desk.commit_ruling(run, mid, payload, **kwargs)
            assert error.value.code == "answer_not_found"
        else:
            ruling, sent, created = desk.commit_ruling(run, mid, payload, **kwargs)
            assert created and sent is None
            assert ruling["found_answer_id"] is None and not ruling.get("sender_deleted")
            retry, retry_sent, retry_created = desk.commit_ruling(run, mid, payload, **kwargs)
            assert not retry_created and retry_sent is None
            assert retry["id"] == ruling["id"]
    finally:
        store.close()


# ------------------------------------------------------------------ rev 7 (P17–P21)


def _setup_fake_os_world(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    boot_id: str = "boot-rev7-cur",
) -> SimpleNamespace:
    from claude_headless import census

    fake_proc = tmp_path / "fake_proc"
    fake_proc.mkdir(exist_ok=True)
    fake_boot = tmp_path / "fake_boot_id"
    fake_boot.write_text(f"{boot_id}\n", encoding="utf-8")
    fake_cg = tmp_path / "fake_cgroup"
    fake_cg.mkdir(exist_ok=True)
    monkeypatch.setattr(process_state, "PROC", fake_proc)
    monkeypatch.setattr(process_state, "BOOT_ID_PATH", fake_boot)
    monkeypatch.setattr(census, "_CGROUP_ROOT", fake_cg)
    return SimpleNamespace(proc=fake_proc, boot_file=fake_boot, cgroup=fake_cg, boot_id=boot_id)


def _write_fake_proc_entry(
    proc_root: Path,
    pid: int,
    *,
    state: str = "S",
    start_ticks: int = 5000,
    environ: dict[str, str] | None = None,
) -> None:
    pdir = proc_root / str(pid)
    pdir.mkdir(parents=True, exist_ok=True)
    stat_line = f"{pid} (agent) {state} " + "0 " * 18 + f"{start_ticks}\n"
    (pdir / "stat").write_text(stat_line, encoding="utf-8")
    raw = b"\0".join(f"{k}={v}".encode("utf-8") for k, v in (environ or {}).items())
    if raw:
        raw += b"\0"
    (pdir / "environ").write_bytes(raw)


def _seed_rev7_session(
    store: Store,
    sid: str,
    *,
    engine: str = "claude",
    role: str = "worker",
    generation: int | None = 3,
    live_state: str = "stopped",
    act_stopped: bool = True,
    drained_generation: int | None = None,
    pid: int | None = None,
    pid_start: int | None = None,
    boot_id: str | None = None,
    run_scope: str | None = None,
    activity: float = NOW - 11_000,
    started: float = NOW - 12_000,
    seat: str | None = None,
    holds_seat: int = 0,
    seat_number: int | None = None,
    purge_state: str | None = None,
) -> None:
    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO sessions (
                id, engine, role, generation, pid, pid_start, boot_id, run_scope,
                holds_seat, seat, seat_number, covered_seq, close_on_done,
                started_at, program_kind,
                live_state, last_activity_at, stop_act_generation, drained_generation
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, ?, 'freestanding', ?, ?, ?, ?)""",
            (
                sid,
                engine,
                role,
                generation if engine != "opencode" else None,
                pid,
                pid_start,
                boot_id,
                run_scope,
                holds_seat,
                seat,
                seat_number,
                started,
                live_state,
                activity,
                generation if (engine != "opencode" and act_stopped) else (0 if act_stopped else None),
                drained_generation,
            ),
        )
    if purge_state is not None:
        _p14_purge_state(store, sid, engine, purge_state)


def _seed_v1_operations_db(db_path: Path) -> None:
    """Create a file-backed store with operations schema strictly at step 1 (no lifecycle_dispositions)."""
    from engine.desk import schema as desk_schema
    from engine.neon_gate import schema as neon_gate_schema

    with Store.open(db_path, create=True) as st:
        for schema in (
            state_schema, alloc_schema, login_schema, desk_schema, neon_gate_schema,
            purge_schema, supervision_schema, warm_schema,
        ):
            schema.ensure(st)
        st.schema(
            "operations",
            (operations_schema.OPERATIONS_SCHEMA[0],),
            min_writer_version=1,
            min_reader_version=1,
        )


def test_p17_schema_room_contract_and_ensure_on_open_activation(
    lifecycle, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P17 (rev 7): operations step 2 DDL/CHECKs, Room fail-closed, ensure-on-open, EQP, and resume auto-expiry."""
    import io

    from engine.operations import clear_lifecycle_disposition
    from engine.store import SCHEMA_CODE_VERSIONS

    _attest(tmp_path, monkeypatch)
    _role_config(tmp_path, monkeypatch, ROLE_LIMITS)
    _setup_fake_os_world(tmp_path, monkeypatch)

    # 1. Step 2 schema, floors 1/1, FK pragma, and CHECK refusals.
    with Store.memory() as st:
        state_schema.ensure(st)
        ver = operations_schema.ensure(st)
        assert ver == len(operations_schema.OPERATIONS_SCHEMA) == SCHEMA_CODE_VERSIONS["operations"][0]
        assert ver >= 2
        row = st.read(
            "SELECT version, min_writer_version, min_reader_version FROM engine_schema WHERE name = 'operations'"
        )[0]
        assert (row["version"], row["min_writer_version"], row["min_reader_version"]) == (ver, 1, 1)
        assert st.read("PRAGMA foreign_keys")[0][0] == 1

        _seed_rev7_session(st, "mgr-p17", engine="opencode", role="manager", seat="role:primary", holds_seat=1, live_state="running", act_stopped=False)
        _seed_rev7_session(st, "cc-p17", engine="claude", generation=2, live_state="stopped", act_stopped=True)
        for bad_sql, params in (
            ("INSERT INTO lifecycle_dispositions VALUES ('cc-p17', NULL, 'settled', 'gone', 'mgr-p17', 1.0)", ()),
            ("INSERT INTO lifecycle_dispositions VALUES ('cc-p17', 0, 'settled', 'gone', 'mgr-p17', 1.0)", ()),
            ("INSERT INTO lifecycle_dispositions VALUES ('cc-p17', 2, 'bogus', 'gone', 'mgr-p17', 1.0)", ()),
            ("INSERT INTO lifecycle_dispositions VALUES ('cc-p17', 2, 'kept', '   ', 'mgr-p17', 1.0)", ()),
        ):
            with pytest.raises(sqlite3.IntegrityError):
                with st.write("operations") as tx:
                    tx.execute(bad_sql, params)

    # 2. Unmigrated v1-only store fails closed on Room.lifecycle_disposition(s) and run_pass(v1_store),
    # while unchanged Room.stopped_undrained_sessions still succeeds on v1.
    db_v1 = tmp_path / "v1_run" / "engine.sqlite3"
    db_v1.parent.mkdir()
    _seed_v1_operations_db(db_v1)
    with Store.open(db_v1) as st:
        _seed_rev7_session(st, "cc-v1", engine="claude", generation=1, live_state="stopped", act_stopped=True)
        room_v1 = Room.over(st)
        assert room_v1.lifecycle_disposition("cc-v1")["code"] == "unknown_coverage"
        assert room_v1.lifecycle_dispositions()["code"] == "unknown_coverage"
        assert room_v1.stopped_undrained_sessions("claude")["ok"] is True
        with pytest.raises(StateRefused) as exc_run:
            lifecycle.run_pass(st, env={}, now=NOW)
        assert exc_run.value.code == "store_read_error"

    # 3. Ensure-on-open activation in cmd_run upgrades the owned v1 store cleanly with zero failed pass.
    monkeypatch.setenv("OC_ENGINE_DIR", str(db_v1.parent))
    monkeypatch.setattr(oc_client, "oc_get", lambda path, *a, **kw: {})
    out = io.StringIO()
    rc = lifecycle.cmd_run(lifecycle.build_parser().parse_args(["run", "--json"]), out=out)
    assert rc == 0, out.getvalue()
    with Store.reader(db_v1, raise_on_stale=True) as reader:
        erow = reader.read(
            "SELECT version, min_writer_version, min_reader_version FROM engine_schema WHERE name = 'operations'"
        )[0]
        assert (erow["version"], erow["min_writer_version"], erow["min_reader_version"]) == (
            SCHEMA_CODE_VERSIONS["operations"][0], 1, 1,
        )

    # 4. Ensure-on-open activation in cmd_handle upgrades a fresh owned v1 store cleanly.
    db_v1_h = tmp_path / "v1_handle" / "engine.sqlite3"
    db_v1_h.parent.mkdir()
    _seed_v1_operations_db(db_v1_h)
    with Store.open(db_v1_h) as st:
        _seed_rev7_session(st, "mgr-h", engine="opencode", role="manager", seat="role:primary", holds_seat=1, live_state="running", act_stopped=False)
        _seed_rev7_session(st, "agy-h", engine="antigravity", generation=1, live_state="stopped", act_stopped=True)
    monkeypatch.setenv("OC_ENGINE_DIR", str(db_v1_h.parent))
    monkeypatch.setenv("OPENCODE_SESSION_ID", "mgr-h")
    out_h = io.StringIO()
    rc_h = lifecycle.cmd_handle(
        lifecycle.build_parser().parse_args(["handle", "agy-h", "--keep", "--reason", "Investigating", "--json"]),
        out=out_h,
    )
    assert rc_h == 0, out_h.getvalue()
    payload_h = json.loads(out_h.getvalue())
    assert payload_h["disposition"] == "kept" and payload_h["generation"] == 1

    # 5. EXPLAIN QUERY PLAN (zero SCAN, zero TEMP B-TREE) & auto-expiry on next_generation (g -> g+1).
    with Store.open(db_v1_h) as st:
        room = Room.over(st)
        traced: list[str] = []
        st.db.set_trace_callback(traced.append)
        try:
            listed = room.lifecycle_dispositions(active_only=True)
            assert listed["ok"] is True and [r["session"] for r in listed["items"]] == ["agy-h"]
        finally:
            st.db.set_trace_callback(None)
        disp_sql = [s for s in traced if "lifecycle_dispositions" in s and s.lstrip().upper().startswith("SELECT")]
        assert disp_sql
        plans = [r[3] for r in st.read("EXPLAIN QUERY PLAN " + disp_sql[-1])]
        assert all("SCAN " not in p and "TEMP B-TREE" not in p and "SEARCH " in p for p in plans), plans

        with st.write("neon_gate") as tx:
            tx.execute(
                "INSERT OR REPLACE INTO neon_gate(id, state, set_at, set_by, version) VALUES (1, 'open', '2026-12-21T00:00:00Z', 'mgr-h', 1)"
            )
        with st.write(("purge", "state")) as tx:
            sessions.record_drained(tx, session="agy-h", generation=1, now=NOW)
            tx.execute(
                "UPDATE sessions SET boot_id = 'boot-rev7-cur', cwd = '/tmp', model = 'google/gemini-4-neon', effort = 'high' WHERE id = 'agy-h'"
            )
        with st.write(("alloc", "operations", "state", "supervision")) as tx:
            sessions.next_generation(
                tx,
                session="agy-h",
                expected_generation=1,
                boot_id="boot-rev7-cur",
                binding_sha256="a" * 64,
                now=NOW + 10,
            )
        assert room.lifecycle_dispositions(active_only=True)["items"] == []
        assert room.lifecycle_disposition("agy-h", active_only=True)["code"] == "not_found"
        all_rows = room.lifecycle_dispositions(active_only=False)
        assert len(all_rows["items"]) == 1 and all_rows["items"][0]["active"] is False
        cleared = clear_lifecycle_disposition(st, session="agy-h", caller="mgr-h", env={"OPENCODE_SESSION_ID": "mgr-h"})
        assert cleared["cleared"] is True


def test_p18_settle_authority_preconditions_liveness_and_transient_reconcile(
    lifecycle, store, external, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P18 (rev 7): --settle authority, session_not_stopped, liveness refusals, CAS, and transient-alive reconcile + Rule C."""
    from engine.desk import schema as desk_schema

    desk_schema.ensure(store)
    os_world = _setup_fake_os_world(tmp_path, monkeypatch, boot_id="boot-rev7-cur")
    _role_config(tmp_path, monkeypatch, ROLE_LIMITS)

    with store.write("state") as tx:
        tx.execute("INSERT INTO cutover(id, boot_id, recorded_at) VALUES (1, 'boot-old-c7', ?)", (NOW - 5000,))

    _seed_rev7_session(store, "mgr-pri", engine="opencode", role="manager", seat="role:primary", holds_seat=1, live_state="running", act_stopped=False, activity=NOW - 10)
    _seed_rev7_session(store, "ses-desk-standing", engine="opencode", role="standing", seat="role:desk", holds_seat=1, live_state="running", act_stopped=False, activity=NOW - 10)
    _seed_rev7_session(store, "ses-worker", engine="opencode", role="worker", live_state="running", act_stopped=False, activity=NOW - 10)
    _seed_rev7_session(store, "ses-cond", engine="opencode", role="conductor", live_state="running", act_stopped=False, activity=NOW - 10)
    _seed_rev7_session(store, "ses-desk-open", engine="opencode", role="desk-run", live_state="running", act_stopped=False, started=NOW - 100, activity=NOW - 10)
    _seed_rev7_session(store, "ses-desk-closed", engine="opencode", role="desk-run", live_state="stopped", act_stopped=True, started=NOW - 200, activity=NOW - 10)
    m1_open = _passed(store, "ses-desk-open", at=NOW - 100)
    m1_closed = _passed(store, "ses-desk-closed", at=NOW - 200)
    with store.write("desk") as tx:
        tx.execute(
            "INSERT INTO desk_runs (run_id, desk_session, dispatcher, m1_message_id, started_at, state, legacy_imported) "
            "VALUES ('DK-REV7-OPEN', 'ses-desk-open', 'ses-desk-standing', ?, ?, 'open', 0)",
            (m1_open, NOW - 100),
        )
        tx.execute(
            "INSERT INTO desk_runs (run_id, desk_session, dispatcher, m1_message_id, started_at, finished_at, state, legacy_imported) "
            "VALUES ('DK-REV7-DONE', 'ses-desk-closed', 'ses-desk-standing', ?, ?, ?, 'finished', 0)",
            (m1_closed, NOW - 200, NOW - 150),
        )

    _seed_rev7_session(store, "agy-pre-c7", engine="antigravity", generation=1, live_state="stopped", act_stopped=True, boot_id=None, purge_state="pending")
    _seed_rev7_session(store, "cc-same-unk", engine="claude", generation=3, live_state="stopped", act_stopped=True, pid=None, pid_start=None, boot_id=os_world.boot_id)
    _seed_rev7_session(store, "cc-running", engine="claude", generation=3, live_state="running", act_stopped=False, boot_id=os_world.boot_id)
    _write_fake_proc_entry(os_world.proc, 41001, state="S", start_ticks=77001)
    _seed_rev7_session(store, "cc-alive", engine="claude", generation=3, live_state="stopped", act_stopped=True, pid=41001, pid_start=77001, boot_id=os_world.boot_id)
    scope_dir = os_world.cgroup / "engine-room.slice" / "oc-neon-p18.scope"
    scope_dir.mkdir(parents=True)
    (scope_dir / "cgroup.events").write_text("populated 1\n", encoding="utf-8")
    _seed_rev7_session(store, "agy-scope", engine="antigravity", generation=2, live_state="stopped", act_stopped=True, boot_id=os_world.boot_id, run_scope="/engine-room.slice/oc-neon-p18.scope")
    _write_fake_proc_entry(os_world.proc, 41002, state="S", start_ticks=77002, environ={"CC_CONTEXT_EXECUTION_ID": "cc-bind", "CC_CONTEXT_GENERATION": "3"})
    _seed_rev7_session(store, "cc-bind", engine="claude", generation=3, live_state="stopped", act_stopped=True, boot_id=os_world.boot_id)
    _write_fake_proc_entry(os_world.proc, 41003, state="S", start_ticks=77003, environ={"AGY_CONTEXT_EXECUTION_ID": "agy-bind", "AGY_CONTEXT_GENERATION": "2"})
    _seed_rev7_session(store, "agy-bind", engine="antigravity", generation=2, live_state="stopped", act_stopped=True, boot_id=os_world.boot_id)
    _seed_rev7_session(store, "oc-row", engine="opencode", generation=None, live_state="stopped", act_stopped=False)
    _seed_rev7_session(store, "agy-purged", engine="antigravity", generation=1, live_state="stopped", act_stopped=True, purge_state="purged")

    pri_env = {"OPENCODE_SESSION_ID": "mgr-pri"}
    desk_env = {"OPENCODE_SESSION_ID": "ses-desk-open"}

    for bad_caller in ("ses-worker", "ses-cond", "ses-desk-closed", "ses-desk-standing"):
        with pytest.raises(StateRefused) as exc_auth:
            lifecycle.handle_unsettled(
                store, session="agy-pre-c7", action="settle", reason="checked",
                caller=bad_caller, env={"OPENCODE_SESSION_ID": bad_caller}, now=NOW,
            )
        assert exc_auth.value.code == "no_authority", bad_caller

    with pytest.raises(StateRefused) as exc_run:
        lifecycle.handle_unsettled(store, session="cc-running", action="settle", reason="checked", caller="mgr-pri", env=pri_env, now=NOW)
    assert exc_run.value.code == "session_not_stopped"
    assert "oc.sh seat close" in exc_run.value.message

    with pytest.raises(StateRefused) as exc_alive:
        lifecycle.handle_unsettled(store, session="cc-alive", action="settle", reason="checked", caller="mgr-pri", env=pri_env, now=NOW)
    assert exc_alive.value.code == "process_still_alive"

    with pytest.raises(StateRefused) as exc_scope:
        lifecycle.handle_unsettled(store, session="agy-scope", action="settle", reason="checked", caller="mgr-pri", env=pri_env, now=NOW)
    assert exc_scope.value.code == "run_scope_populated"

    for bind_sid in ("cc-bind", "agy-bind"):
        with pytest.raises(StateRefused) as exc_bind:
            lifecycle.handle_unsettled(store, session=bind_sid, action="settle", reason="checked", caller="mgr-pri", env=pri_env, now=NOW)
        assert exc_bind.value.code == "binding_process_alive", bind_sid

    with pytest.raises(StateRefused) as exc_oc:
        lifecycle.handle_unsettled(store, session="oc-row", action="settle", reason="checked", caller="mgr-pri", env=pri_env, now=NOW)
    assert exc_oc.value.code == "invalid_argument"

    with pytest.raises(StateRefused) as exc_purged:
        lifecycle.handle_unsettled(store, session="agy-purged", action="settle", reason="checked", caller="mgr-pri", env=pri_env, now=NOW)
    assert exc_purged.value.code == "session_deleted"

    with pytest.raises(StateRefused) as exc_gen:
        lifecycle.handle_unsettled(store, session="cc-same-unk", action="settle", reason="checked", expected_generation=99, caller="mgr-pri", env=pri_env, now=NOW)
    assert exc_gen.value.code == "stale_generation"

    res_a = lifecycle.handle_unsettled(store, session="agy-pre-c7", action="settle", reason="Rebooted since C7", caller="mgr-pri", env=pri_env, now=NOW)
    assert res_a["status"] == "settled" and res_a["changed"] is True and res_a["probe"]["ended_on_later_boot"] is True

    res_b = lifecycle.handle_unsettled(store, session="cc-same-unk", action="settle", reason="Verified gone in /proc", expected_generation=3, caller="ses-desk-open", env=desk_env, now=NOW)
    assert res_b["status"] == "settled" and res_b["changed"] is True and res_b["probe"]["process"] == "not known"

    row_a = _row(store, "agy-pre-c7")
    assert row_a["drained_generation"] is None and row_a["live_state"] == "stopped" and row_a["purge_state"] == "pending"
    row_b = _row(store, "cc-same-unk")
    assert row_b["drained_generation"] is None and row_b["live_state"] == "stopped"
    assert "agy-pre-c7" in {r["id"] for r in Room.over(store).stopped_undrained_sessions("antigravity")["items"]}
    assert "cc-same-unk" in {r["id"] for r in Room.over(store).stopped_undrained_sessions("claude")["items"]}

    res_b2 = lifecycle.handle_unsettled(store, session="cc-same-unk", action="settle", reason="Repeat check", caller="mgr-pri", env=pri_env, now=NOW + 1)
    assert res_b2["status"] == "already_settled" and res_b2["changed"] is False

    with store.write("state") as tx:
        tx.execute("DELETE FROM sessions WHERE id IN ('cc-running', 'cc-alive', 'agy-scope', 'cc-bind', 'agy-bind')")
    ledger1 = _pass(lifecycle, store, now=NOW)
    assert ledger1["desk"] == []
    assert {item["session"] for item in ledger1["suppressed"]} >= {"agy-pre-c7", "cc-same-unk"}

    _write_fake_proc_entry(os_world.proc, 41099, state="S", start_ticks=77099)
    _claude_status(SimpleNamespace(pid=41099, pid_start=77099), "idle")
    with store.write("state") as tx:
        tx.execute("UPDATE sessions SET pid = 41099, pid_start = 77099 WHERE id = 'cc-same-unk'")
    ledger2 = _pass(lifecycle, store, now=NOW + 10)
    assert "cc-same-unk" in ledger2["reconciled"]
    assert "cc-same-unk" in external.stops
    assert external.before_stop[-1]["live_state"] == "running"
    assert _row(store, "cc-same-unk")["live_state"] == "stopped"


def test_p19_keep_and_clear_reconcile_rules_a_b_skip_rule_c_and_resume_expiry(
    lifecycle, store, external, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P19 (rev 7): --keep/--clear reconcile alive & gone, run Rules A & B, skip Rule C, and auto-expire on resume."""
    import io

    from engine.desk import schema as desk_schema
    from engine.neon_gate import schema as neon_gate_schema

    desk_schema.ensure(store)
    neon_gate_schema.ensure(store)
    os_world = _setup_fake_os_world(tmp_path, monkeypatch, boot_id="boot-rev7-keep")
    _role_config(tmp_path, monkeypatch, ROLE_LIMITS)

    _seed_rev7_session(store, "mgr-pri", engine="opencode", role="manager", seat="role:primary", holds_seat=1, live_state="running", act_stopped=False, activity=NOW - 10)
    _seed_rev7_session(store, "ses-desk-standing", engine="opencode", role="standing", seat="role:desk", holds_seat=1, live_state="running", act_stopped=False, activity=NOW - 10)
    _seed_rev7_session(store, "ses-desk-open", engine="opencode", role="desk-run", live_state="running", act_stopped=False, started=NOW - 50, activity=NOW - 10)
    m1_keep = _passed(store, "ses-desk-open", at=NOW - 50)
    with store.write("desk") as tx:
        tx.execute(
            "INSERT INTO desk_runs (run_id, desk_session, dispatcher, m1_message_id, started_at, state, legacy_imported) "
            "VALUES ('DK-REV7-KEEP', 'ses-desk-open', 'ses-desk-standing', ?, ?, 'open', 0)",
            (m1_keep, NOW - 50),
        )

    _seed_rev7_session(store, "cc-keep-stuck", engine="claude", generation=3, live_state="stopped", act_stopped=True, boot_id=os_world.boot_id, activity=NOW - 11_000)
    _write_fake_proc_entry(os_world.proc, 42001, state="S", start_ticks=88001)
    _claude_status(SimpleNamespace(pid=42001, pid_start=88001), "unrecognized")
    _seed_rev7_session(store, "cc-keep-turn", engine="claude", generation=3, live_state="running", act_stopped=False, pid=42001, pid_start=88001, boot_id=os_world.boot_id, activity=NOW - 11_000)
    _seed_rev7_session(store, "cc-keep-proc", engine="antigravity", generation=3, live_state="running", act_stopped=False, boot_id=os_world.boot_id, activity=NOW - 11_000)
    _write_fake_proc_entry(os_world.proc, 42002, state="S", start_ticks=88002)
    _claude_status(SimpleNamespace(pid=42002, pid_start=88002), "idle")
    _seed_rev7_session(store, "cc-keep-rule-a", engine="claude", role="standing", generation=3, live_state="running", act_stopped=False, pid=42002, pid_start=88002, boot_id=os_world.boot_id, seat="role:inbox", holds_seat=1, seat_number=1, activity=NOW - 100)
    _passed(store, "cc-keep-rule-a", to="role:inbox", at=NOW - 4000)
    _write_fake_proc_entry(os_world.proc, 42003, state="S", start_ticks=88003)
    _claude_status(SimpleNamespace(pid=42003, pid_start=88003), "idle")
    _seed_rev7_session(store, "cc-keep-rule-b", engine="claude", role="desk-run", generation=3, live_state="running", act_stopped=False, pid=42003, pid_start=88003, boot_id=os_world.boot_id, started=NOW - 4000, activity=NOW - 100)
    _seed_rev7_session(store, "oc-keep-refuse", engine="opencode", generation=None, live_state="running", act_stopped=False)
    _seed_rev7_session(store, "agy-keep-purged", engine="antigravity", generation=1, live_state="stopped", act_stopped=True, purge_state="purged")

    pri_env = {"OPENCODE_SESSION_ID": "mgr-pri"}
    desk_env = {"OPENCODE_SESSION_ID": "ses-desk-open"}

    with pytest.raises(StateRefused) as exc_blank:
        lifecycle.handle_unsettled(store, session="cc-keep-stuck", action="keep", reason="   ", caller="mgr-pri", env=pri_env, now=NOW)
    assert exc_blank.value.code == "invalid_argument"
    with pytest.raises(StateRefused) as exc_oc:
        lifecycle.handle_unsettled(store, session="oc-keep-refuse", action="keep", reason="hold", caller="mgr-pri", env=pri_env, now=NOW)
    assert exc_oc.value.code == "invalid_argument"
    with pytest.raises(StateRefused) as exc_purged:
        lifecycle.handle_unsettled(store, session="agy-keep-purged", action="keep", reason="hold", caller="mgr-pri", env=pri_env, now=NOW)
    assert exc_purged.value.code == "session_deleted"

    for idx, sid in enumerate(("cc-keep-stuck", "cc-keep-turn", "cc-keep-proc", "cc-keep-rule-a", "cc-keep-rule-b")):
        caller, env = ("ses-desk-open", desk_env) if idx % 2 == 0 else ("mgr-pri", pri_env)
        res = lifecycle.handle_unsettled(store, session=sid, action="keep", reason=f"Holding {sid}", caller=caller, env=env, now=NOW)
        assert res["disposition"] == "kept" and res["generation"] == 3

    room = Room.over(store)
    assert room.lifecycle_disposition("cc-keep-stuck")["data"]["disposition"] == "kept"
    assert len(room.lifecycle_dispositions(active_only=True)["items"]) == 5
    assert "cc-keep-stuck" in {r["id"] for r in room.stopped_undrained_sessions("claude")["items"]}
    assert "cc-keep-turn" in {r["id"] for r in room.running_sessions(engine="claude", live=False)["items"]}

    holds_out = io.StringIO()
    assert lifecycle.cmd_holds(lifecycle.build_parser().parse_args(["holds", "--disposition", "kept", "--json"]), store=store, out=holds_out) == 0
    assert len(json.loads(holds_out.getvalue())["items"]) == 5

    ledger1 = _pass(lifecycle, store, now=NOW)
    assert ledger1["desk"] == []
    assert "cc-keep-turn" in ledger1["kept"]
    assert ("inbox", "cc-keep-rule-a", lifecycle.ACTOR) in external.replacements
    assert "cc-keep-rule-b" in external.stops
    assert "cc-keep-turn" not in external.stops and "cc-keep-stuck" not in external.stops

    for sid in ("cc-keep-rule-a", "cc-keep-rule-b"):
        lifecycle.handle_unsettled(store, session=sid, action="clear", caller="mgr-pri", env=pri_env, now=NOW + 1)
    with store.write("state") as tx:
        tx.execute("DELETE FROM sessions WHERE id IN ('cc-keep-rule-a', 'cc-keep-rule-b')")

    _write_fake_proc_entry(os_world.proc, 42010, state="S", start_ticks=88010)
    _claude_status(SimpleNamespace(pid=42010, pid_start=88010), "idle")
    with store.write("state") as tx:
        tx.execute("UPDATE sessions SET pid = 42010, pid_start = 88010 WHERE id = 'cc-keep-stuck'")
    with store.write("state") as tx:
        tx.execute("UPDATE sessions SET pid = 42099, pid_start = 88099 WHERE id = 'cc-keep-proc'")

    external.stops.clear()
    ledger2 = _pass(lifecycle, store, now=NOW + 5)
    assert "cc-keep-stuck" in ledger2["reconciled"]
    assert _row(store, "cc-keep-stuck")["live_state"] == "running"
    assert "cc-keep-stuck" in ledger2["kept"]
    assert external.stops == []
    assert "cc-keep-proc" in ledger2["reconciled"]
    assert _row(store, "cc-keep-proc")["live_state"] == "stopped"
    assert _row(store, "cc-keep-proc")["ended_by_act"] is False

    clr = lifecycle.handle_unsettled(store, session="cc-keep-turn", action="clear", caller="mgr-pri", env=pri_env, now=NOW + 10)
    assert clr["status"] == "cleared" and clr["cleared"] is True
    ledger3 = _pass(lifecycle, store, now=NOW + 15)
    assert "lifecycle-unsettled:cc-keep-turn:3:turn_not_known" in ledger3["desk"]

    with store.write("neon_gate") as tx:
        tx.execute(
            "INSERT OR REPLACE INTO neon_gate(id, state, set_at, set_by, version) VALUES (1, 'open', '2026-12-21T00:00:00Z', 'mgr-pri', 1)"
        )
    with store.write(("purge", "state")) as tx:
        sessions.record_drained(tx, session="cc-keep-proc", generation=3, now=NOW + 15)
        tx.execute("UPDATE sessions SET cwd = '/tmp', model = 'google/gemini-4-neon', effort = 'high' WHERE id = 'cc-keep-proc'")
    with store.write(("alloc", "operations", "state", "supervision")) as tx:
        sessions.next_generation(
            tx, session="cc-keep-proc", expected_generation=3, boot_id=os_world.boot_id,
            binding_sha256="b" * 64, now=NOW + 20,
        )
    assert room.lifecycle_disposition("cc-keep-proc", active_only=True)["code"] == "not_found"
    assert "cc-keep-proc" not in {r["session"] for r in room.lifecycle_dispositions(active_only=True)["items"]}


def test_p20_escalation_text_desk_instruction_and_end_to_end_desk_handling(
    lifecycle, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P20 (rev 7): escalation line 4, agents/memory/desk.md paragraph, and end-to-end Desk handling."""
    from test_desk_closed_sender_ruling import (
        _draft_payload, _open_world, _patch_opencode_sessions, _start_run,
    )

    _attest(tmp_path, monkeypatch, "oc-lifecycle")
    _role_config(tmp_path, monkeypatch, ROLE_LIMITS)
    os_world = _setup_fake_os_world(tmp_path, monkeypatch, boot_id="boot-rev7-desk")
    monkeypatch.setattr(oc_client, "oc_get", lambda path, *a, **kw: {})
    monkeypatch.setattr(oc_client, "oc_recent_messages", lambda sid, n=20, **kw: [])

    desk_md = (ROOT / "agents" / "memory" / "desk.md").read_text(encoding="utf-8")
    assert "oc.sh seat close" in desk_md
    assert "oc.sh lifecycle handle" in desk_md
    assert "stopped and drained" not in desk_md

    store, room, desk, _cfg = _open_world(tmp_path)
    try:
        warm_schema.ensure(store)
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET role = 'standing' WHERE role IN ('inbox', 'desk')")
            tx.execute("UPDATE sessions SET last_activity_at = ?, started_at = ? WHERE engine = 'opencode'", (NOW - 10, NOW - 100))
        _patch_opencode_sessions(monkeypatch)
        _seed_rev7_session(store, "cc-desk-unk", engine="claude", generation=2, live_state="stopped", act_stopped=True, boot_id=os_world.boot_id)
        ledger1 = lifecycle.run_pass(store, env={}, now=NOW)
        key = "lifecycle-unsettled:cc-desk-unk:2:process_not_known"
        assert key in ledger1["desk"]
        msg = dict(store.read("SELECT * FROM messages WHERE key = ?", (key,))[0])
        assert msg["kind"] == "notice"
        assert "oc.sh seat close <S>" in msg["body"]
        assert "oc.sh lifecycle handle <S> --settle --reason-file F" in msg["body"]
        assert "oc.sh lifecycle handle <S> --keep --reason-file F" in msg["body"]
        assert msg["body"].index("oc.sh seat close <S>") < msg["body"].index("oc.sh lifecycle handle <S> --settle")

        with store.write("state") as tx:
            tx.execute(
                "UPDATE messages SET state='passed', passed_to='ses_desk', passed_seq=1, claims=1 WHERE id=?",
                (msg["id"],),
            )
        run_id = "DK-20261221-000020"
        worker = _start_run(desk, run_id, [msg["id"]])
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET started_at = ?, last_activity_at = ? WHERE id = ?", (NOW, NOW, worker))

        settled = lifecycle.handle_unsettled(
            store, session="cc-desk-unk", action="settle", reason="Confirmed absent in /proc",
            expected_generation=2, caller=worker, env={"OPENCODE_SESSION_ID": worker}, now=NOW + 5,
        )
        assert settled["status"] == "settled"
        ruling, sent, created = desk.commit_ruling(
            run_id, msg["id"], _draft_payload(root_message_id=msg["id"], program=None),
            deliver="recorded", caller=worker, env={"OPENCODE_SESSION_ID": worker}, now=NOW + 6,
        )
        assert created and sent is None and ruling["id"]

        probes: list[tuple[Any, ...]] = []
        real_read = lifecycle.read_process

        def spy_read(*args, **kwargs):
            probes.append(args)
            return real_read(*args, **kwargs)

        monkeypatch.setattr(lifecycle, "read_process", spy_read)
        ledger2 = lifecycle.run_pass(store, env={}, now=NOW + 300)
        assert ledger2["desk"] == []
        assert len(probes) >= 1
    finally:
        store.close()


def test_p21_seven_row_pending_legacy_neon_cohort_via_single_session_settle(
    lifecycle, store, external, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P21 (rev 7): 7-row pending legacy Neon cohort settled via single-session --settle + carried_boot."""
    import io

    _setup_fake_os_world(tmp_path, monkeypatch, boot_id="boot-rev7-cur")
    _role_config(tmp_path, monkeypatch, ROLE_LIMITS)

    with store.write("state") as tx:
        tx.execute("INSERT INTO cutover(id, boot_id, recorded_at) VALUES (1, 'boot-pre-c7', ?)", (NOW - 5000,))

    _seed_rev7_session(store, "mgr-pri", engine="opencode", role="manager", seat="role:primary", holds_seat=1, live_state="running", act_stopped=False)
    _seed_rev7_session(
        store, "agy-695c90f0", engine="antigravity", role="worker", generation=1,
        live_state="stopped", act_stopped=True, drained_generation=None,
        pid=None, pid_start=None, boot_id=None, purge_state="pending",
    )

    reason_file = tmp_path / "reason.txt"
    reason_file.write_text("Pre-C7 legacy Neon row proved gone by kernel boot change ([ap:YQC9XH]).\n", encoding="utf-8")
    monkeypatch.setenv("OPENCODE_SESSION_ID", "mgr-pri")

    out = io.StringIO()
    rc = lifecycle.cmd_handle(
        lifecycle.build_parser().parse_args([
            "handle", "agy-695c90f0", "--settle", "--reason-file", str(reason_file), "--json",
        ]),
        store=store,
        out=out,
    )
    assert rc == 0, out.getvalue()
    receipt = json.loads(out.getvalue())
    assert receipt["status"] == "settled"
    assert receipt["probe"]["ended_on_later_boot"] is True
    assert _row(store, "agy-695c90f0")["drained_generation"] is None
    assert _row(store, "agy-695c90f0")["purge_state"] == "pending"
    assert Room.over(store).lifecycle_disposition("agy-695c90f0")["data"]["disposition"] == "settled"

    ledger = _pass(lifecycle, store, now=NOW)
    assert ledger["desk"] == []
    assert any(item["session"] == "agy-695c90f0" for item in ledger["suppressed"])


@pytest.mark.parametrize("stop_mode", ["handoff", "card_close", "close_on_done"])
def test_stop_act_opencode_handoff_and_card_close_survive_reconcile_and_settle_after_turn(
    lifecycle, store, external, stop_mode: str,
) -> None:
    """Defect A ([ap:MTAN2E] rev 2): OpenCode act stops survive mid-stop reconcile and settle after the turn ends."""
    from engine.state import seat_write_modules

    prog = f"[ap:SA{stop_mode[:4].upper()}]"
    with store.write("state") as tx:
        tx.execute(
            "INSERT INTO programs(id, kind, title, started_at, started_by, excluded_families, lifecycle) "
            "VALUES (?, 'full', 'Stop Act Proof', ?, 'ses_pri', '[]', 'open')",
            (prog, NOW - 500),
        )
        tx.execute(
            """INSERT INTO sessions (
                id, engine, role, holds_seat, seat, seat_number, covered_seq, close_on_done,
                started_at, program_kind, live_state, last_activity_at
            ) VALUES ('ses_pri', 'opencode', 'manager', 1, 'role:primary', 1, 0, 0, ?, 'freestanding', 'running', ?)""",
            (NOW - 500, NOW - 10),
        )
        tx.execute(
            """INSERT INTO sessions (
                id, engine, program, role, holds_seat, seat, seat_number, covered_seq, close_on_done,
                started_at, program_kind, live_state, last_activity_at
            ) VALUES ('ses_out', 'opencode', ?, 'conductor', 1, ?, 1, 0, ?, ?, 'program', 'running', ?)""",
            (prog, f"program:{prog}", 1 if stop_mode == "close_on_done" else 0, NOW - 400, NOW - 10),
        )
        if stop_mode == "handoff":
            tx.execute(
                """INSERT INTO sessions (
                    id, engine, program, role, holds_seat, covered_seq, close_on_done,
                    started_at, program_kind, live_state, last_activity_at
                ) VALUES ('ses_succ', 'opencode', ?, 'conductor', 0, 0, 0, ?, 'program', 'running', ?)""",
                (prog, NOW - 5, NOW - 5),
            )
            external.recent["ses_succ"] = [{"info": {"time": {"created": int(NOW * 1000)}}}]
        else:
            m_row, _ = messages.insert_message(
                tx,
                key=f"sa-input:{stop_mode}",
                kind="steer",
                sender="ses_pri",
                to="ses_out",
                body="Complete the assigned step.",
                delivery="steer",
                wake="now",
                now=NOW - 20,
            )
            tx.execute(
                "UPDATE messages SET state = 'passed', passed_to = 'ses_out', passed_seq = 1, passed_at = ?, claims = 1 WHERE id = ?",
                (NOW - 15, m_row["id"]),
            )
            mid = int(m_row["id"])

    external.recent["ses_pri"] = [{"info": {"time": {"created": int(NOW * 1000)}}}]

    if stop_mode == "handoff":
        with store.write(seat_write_modules()) as tx:
            sessions.seat(
                tx,
                seat=f"program:{prog}",
                session="ses_succ",
                expect_holder="ses_out",
                first_input={
                    "key": "sa-handoff-boot",
                    "kind": "steer",
                    "sender": "ses_pri",
                    "body": "Handoff boot.",
                    "delivery": "steer",
                },
                caller="ses_pri",
                env={"OPENCODE_SESSION_ID": "ses_pri"},
                handoff_close_outgoing=True,
                now=NOW,
            )
    else:
        sessions.stop(
            store,
            caller="ses_out",
            covers=mid,
            kind="done",
            close=(stop_mode == "card_close"),
            env={"OPENCODE_SESSION_ID": "ses_out"},
            now=NOW,
        )

    stopped_row = _row(store, "ses_out")
    assert stopped_row["live_state"] == "stopped"
    assert stopped_row["stop_act_generation"] == 0
    assert stopped_row["ended_by_act"] is True

    # Tick 1 (mid-stop window, before oc_interrupt / native turn end): still active in OpenCode.
    external.active["ses_out"] = {}
    ledger1 = _pass(lifecycle, store, now=NOW + 5)
    assert "ses_out" in ledger1["reconciled"]
    reconciled_row = _row(store, "ses_out")
    assert reconciled_row["live_state"] == "running"
    assert reconciled_row["stop_act_generation"] == 0
    assert reconciled_row["ended_by_act"] is True

    # Tick 2 (300 s later, far below 10,800 s conductor idle limit): no longer active -> settles back to stopped.
    external.active.clear()
    external.recent_calls.clear()
    external.recent["ses_out"] = [{"info": {"time": {"created": int((NOW + 5) * 1000)}}}]
    ledger2 = _pass(lifecycle, store, now=NOW + 300)
    assert "ses_out" in ledger2["reconciled"]
    settled_row = _row(store, "ses_out")
    assert settled_row["live_state"] == "stopped"
    assert settled_row["stop_act_generation"] == 0
    assert settled_row["ended_by_act"] is True
    running_in_prog = {r["id"] for r in Room(store).running_sessions(program=prog, live=False)["items"]}
    assert "ses_out" not in running_in_prog
    assert external.stops == []
    assert "ses_out" not in external.recent_calls


@pytest.mark.parametrize(
    "exc",
    [
        ConnectionError("OpenCode socket refused."),
        oc_client.OpenCodeError(503, "unavailable", "OpenCode temporarily down."),
    ],
)
def test_stop_act_opencode_unreachable_observation_never_settles(
    lifecycle, store, external, monkeypatch: pytest.MonkeyPatch, exc: Exception,
) -> None:
    """Defect A ([ap:MTAN2E] rev 2): failed oc_status stays not known with zero settlement and one Desk notice."""
    _seed(store, "ses_pri_unr", engine="opencode", role="manager", seat="role:primary", activity=NOW)
    _seed(store, "ses_unr_act", engine="opencode", role="conductor", activity=NOW)
    with store.write(park_write_modules()) as tx:
        sessions.mark_stopped(
            tx, session="ses_unr_act", cause="act", by="ses_pri_unr",
            env={"OPENCODE_SESSION_ID": "ses_pri_unr"}, now=NOW,
        )
    external.active["ses_unr_act"] = {}
    external.recent["ses_pri_unr"] = [{"info": {"time": {"created": int(NOW * 1000)}}}]
    _pass(lifecycle, store, now=NOW + 5)
    assert _row(store, "ses_unr_act")["live_state"] == "running"
    assert _row(store, "ses_unr_act")["stop_act_generation"] == 0
    assert _row(store, "ses_unr_act")["ended_by_act"] is True

    def fail_get(path: str, *args, **kwargs):
        assert path == "/api/session/active"
        raise exc

    monkeypatch.setattr(oc_client, "oc_get", fail_get)
    _pass(lifecycle, store, now=NOW + 300)
    still = _row(store, "ses_unr_act")
    assert still["live_state"] == "running"
    assert still["stop_act_generation"] == 0
    assert still["ended_by_act"] is True
    date = datetime.fromtimestamp(NOW + 300, timezone.utc).date().isoformat()
    notices = _desk_items(store, f"lifecycle-unsettled:opencode-server:{date}:unreachable")
    assert len(notices) == 1 and notices[0]["kind"] == "notice"


def test_stop_act_opencode_404_cause_gone_sets_no_stop_act(
    lifecycle, store, external,
) -> None:
    """Defect A ([ap:MTAN2E] rev 2): OpenCode HTTP 404 (cause='gone') never sets stop_act_generation or ended_by_act."""
    _seed(store, "ses_gone_404", engine="opencode", role="worker", activity=NOW - 10)
    external.recent["ses_gone_404"] = oc_client.OpenCodeError(404, "not found", "Session deleted.")
    _pass(lifecycle, store, now=NOW)
    row = _row(store, "ses_gone_404")
    assert row["live_state"] == "stopped"
    assert row["stop_act_generation"] is None
    assert row["ended_by_act"] is False
    assert external.stops == []


def test_stop_act_opencode_mail_and_settlement_serialization(
    lifecycle, store, external, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defect A ([ap:MTAN2E] rev 2): Mail pass_one and Phase 1 settlement preserve admission in every ordering."""
    from engine.msg.worker import pass_one

    _seed(store, "ses_pri_ser", engine="opencode", role="manager", seat="role:primary", activity=NOW)
    _seed(store, "ses_adm_first", engine="opencode", role="conductor", activity=NOW)
    _seed(store, "ses_settle_first", engine="opencode", role="conductor", activity=NOW)
    _seed(store, "ses_race_tx", engine="opencode", role="conductor", activity=NOW)
    with store.write(park_write_modules()) as tx:
        for sid in ("ses_adm_first", "ses_settle_first", "ses_race_tx"):
            sessions.mark_stopped(
                tx, session=sid, cause="act", by="ses_pri_ser",
                env={"OPENCODE_SESSION_ID": "ses_pri_ser"}, now=NOW,
            )

    # Reconcile all three to running while still active in OpenCode.
    external.active.update({"ses_adm_first": {}, "ses_settle_first": {}, "ses_race_tx": {}})
    external.recent["ses_pri_ser"] = [{"info": {"time": {"created": int(NOW * 1000)}}}]
    _pass(lifecycle, store, now=NOW + 5)
    for sid in ("ses_adm_first", "ses_settle_first", "ses_race_tx"):
        row = _row(store, sid)
        assert (row["live_state"], row["stop_act_generation"], row["ended_by_act"]) == ("running", 0, True)

    sent_prompts: list[str] = []

    def _deliver_oc(sid: str, body: str, delivery: Any = None, *, id: Any = None):
        sent_prompts.append(sid)
        return 200, {"id": id or f"msg_{len(sent_prompts)}"}

    # (a) Admission before settlement: Mail pass_one clears stop_act_generation on reconciled-running row.
    with store.write("state") as tx:
        m_adm, _ = messages.insert_message(
            tx, key="ser:adm-first", kind="steer", sender="ses_pri_ser",
            to="ses_adm_first", body="New turn.", delivery="steer", wake="now", now=NOW + 10,
        )
    p_adm = pass_one(
        store, m_adm["id"], halt_lock_path=tmp_path / "no-halt.lock",
        opencode_prompt=_deliver_oc, read_proc=lambda *_a, **_kw: "alive",
        capture_self_witness=lambda _c: {"pid": 100, "pid_start": 1, "boot_id": "b1"},
        catalog={"models": {}, "rules": {}}, clock=lambda: NOW + 11,
    )
    assert p_adm["outcome"] == "passed", p_adm
    adm_row = _row(store, "ses_adm_first")
    assert (adm_row["live_state"], adm_row["stop_act_generation"], adm_row["ended_by_act"]) == ("running", None, False)

    # (b) Settlement before admission + (c) inside-tx re-check race on ses_race_tx.
    from engine.state import resume_write_modules

    external.active.clear()
    external.recent["ses_adm_first"] = [{"info": {"time": {"created": int((NOW + 290) * 1000)}}}]
    external.recent["ses_race_tx"] = [{"info": {"time": {"created": int((NOW + 290) * 1000)}}}]
    real_write = store.write
    raced = {"done": False}

    def racing_write(modules, *args, **kwargs):
        if modules == "state" and not raced["done"]:
            raced["done"] = True
            with real_write(resume_write_modules()) as rtx:
                sessions.mark_running(rtx, session="ses_race_tx", actor="engine", reconcile=False, now=NOW + 299)
        return real_write(modules, *args, **kwargs)

    monkeypatch.setattr(store, "write", racing_write)
    _pass(lifecycle, store, now=NOW + 300)
    monkeypatch.setattr(store, "write", real_write)

    # ses_adm_first stayed running (admission won before tick).
    assert (_row(store, "ses_adm_first")["live_state"], _row(store, "ses_adm_first")["ended_by_act"]) == ("running", False)
    # ses_race_tx stayed running (concurrent admission observed inside settlement tx skipped settlement).
    assert raced["done"] is True
    race_row = _row(store, "ses_race_tx")
    assert (race_row["live_state"], race_row["stop_act_generation"], race_row["ended_by_act"]) == ("running", None, False)
    # ses_settle_first settled to stopped, then Mail pass_one immediately resumes it cleanly.
    settled_row = _row(store, "ses_settle_first")
    assert (settled_row["live_state"], settled_row["stop_act_generation"], settled_row["ended_by_act"]) == ("stopped", 0, True)

    with store.write("state") as tx:
        m_after, _ = messages.insert_message(
            tx, key="ser:after-settle", kind="steer", sender="ses_pri_ser",
            to="ses_settle_first", body="Resume after settlement.", delivery="steer", wake="now", now=NOW + 305,
        )
    p_after = pass_one(
        store, m_after["id"], halt_lock_path=tmp_path / "no-halt.lock",
        opencode_prompt=_deliver_oc, read_proc=lambda *_a, **_kw: "alive",
        capture_self_witness=lambda _c: {"pid": 100, "pid_start": 1, "boot_id": "b1"},
        catalog={"models": {}, "rules": {}}, clock=lambda: NOW + 306,
    )
    assert p_after["outcome"] == "passed", p_after
    resumed_row = _row(store, "ses_settle_first")
    assert (resumed_row["live_state"], resumed_row["stop_act_generation"], resumed_row["ended_by_act"]) == ("running", None, False)

    # Subsequent tick with ses_settle_first inactive leaves the newly admitted session running.
    external.recent["ses_settle_first"] = [{"info": {"time": {"created": int((NOW + 350) * 1000)}}}]
    _pass(lifecycle, store, now=NOW + 360)
    assert (_row(store, "ses_settle_first")["live_state"], _row(store, "ses_settle_first")["ended_by_act"]) == ("running", False)


def test_distinct_stop_not_known_fault_codes_do_not_collide(
    lifecycle, store, child, monkeypatch,
):
    """[ap:NW7P8Q] Item 2B: host_unreachable and proc_entries_unreadable get distinct keys while repeats deduplicate."""
    _seed(store, "cc-collide", engine="claude", child=child, activity=NOW - 10_801)
    monkeypatch.setattr(oc_client, "oc_get", lambda path, *a, **kw: {})

    mode = {"step": "host_down"}

    class _Host:
        def call(self, method: str, **params: Any) -> dict[str, Any]:
            assert method == "close_session"
            if mode["step"] == "host_down":
                raise oc_backend.SeatError(
                    "❌ no Claude host at /tmp/opencode/cc-1000/host.sock (ConnectionRefusedError).",
                    oc_backend.EXIT_NO_HOST,
                )
            return {
                "status": "not_known",
                "code": "proc_entries_unreadable",
                "reason": "close",
                "pids": [child.pid],
                "scope": "identity_carrying_only",
                "detail": "not known (unreadable same-user /proc entries)",
                "unknown_proc_entries": [
                    {"pid": 2707136, "step": "environ", "error": "PermissionError: [Errno 13] Permission denied"},
                ],
            }

    host = _Host()
    key_host = "lifecycle-unsettled:cc-collide:3:stop_not_known:host_unreachable"
    key_proc = "lifecycle-unsettled:cc-collide:3:stop_not_known:proc_entries_unreadable"

    # Pass 1: host unreachable -> files host_unreachable notice (Core marks stopped, child stays alive).
    ledger1 = lifecycle.run_pass(store, env={}, host=host, now=NOW)
    assert key_host in ledger1["desk"]
    assert len(_desk_items(store, key_host)) == 1

    # Pass 2: host returns, Phase 1 reconciles running, Phase 2 hits proc_entries_unreadable -> distinct notice!
    mode["step"] = "proc_unreadable"
    ledger2 = lifecycle.run_pass(store, env={}, host=host, now=NOW + 300)
    assert "cc-collide" in ledger2["reconciled"]
    assert key_proc in ledger2["desk"]
    assert len(_desk_items(store, key_proc)) == 1

    # Pass 3: repeated proc_entries_unreadable deduplicates without creating a third notice.
    ledger3 = lifecycle.run_pass(store, env={}, host=host, now=NOW + 600)
    assert key_proc in ledger3["desk"]

    all_rows = store.read(
        'SELECT key, kind, sender, "to", body FROM messages WHERE key LIKE ? ORDER BY id ASC',
        ("lifecycle-unsettled:cc-collide:3:%",),
    )
    assert [row["key"] for row in all_rows] == [key_host, key_proc]
    assert "ConnectionRefusedError" in all_rows[0]["body"]
    assert "proc_entries_unreadable" in all_rows[1]["body"]
