"""LOCKED lifecycle rev 4, lane L2: P3, P8, P10b and P13.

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
                live_state, activity, 3 if host and act_stopped else None,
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

    def stop(sid: str, *, store=None, room=None, host=None, env=None, attested_actor=False):
        assert store is not None and store._tx is None
        assert attested_actor is True
        if sid in state.stop_raises:
            raise state.stop_raises[sid]
        state.before_stop.append(_row(store, sid))
        kind, name = identity.attested_unit(environ=env)
        assert kind == "job"
        with store.write(park_write_modules()) as tx:
            result = sessions.mark_stopped(
                tx, session=sid, cause="act", actor=f"job:{name}",
                attested_actor=True, env=env, now=NOW,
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
        "job:oc-lifecycle", "role:desk", "ask",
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
    assert len(rows) == 1 and rows[0]["to"] == "role:desk" and rows[0]["kind"] == "ask"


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
    assert len(rows) == 1 and rows[0]["kind"] == "ask"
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
    assert len(rows) == 1 and rows[0]["kind"] == "ask" and rows[0]["to"] == "role:desk"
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
    assert lines[3] == "Available actions: retry the stop, resume by hand, purge, or replace the holder."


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
        "job:oc-lifecycle", "role:desk", "ask",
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
        "job:oc-lifecycle", "role:desk", "ask",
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
        "job:oc-lifecycle", "role:desk", "ask",
    )
    _assert_oc_seat_body_shape(
        server_rows[0]["body"],
        sid="opencode-server",
        generation=utc_date,
        reason="unreachable",
        expected_facts={"engine": "opencode", "pid": None},
    )


@pytest.mark.parametrize(
    ("failing_sid", "engine", "expected_gen", "exc_factory", "expected_type", "expected_msg"),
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
        ),
        (
            "ses_abort_502",
            "opencode",
            None,
            lambda: RuntimeError("OpenCode engine stop failed for ses_abort_502 (HTTP 502): bad gateway"),
            "RuntimeError",
            "HTTP 502): bad gateway",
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
        ),
    ],
)
def test_j4_02_stop_door_raise_files_stop_not_known_and_continues_to_next_row(
    lifecycle, store, external, child, failing_sid, engine, expected_gen, exc_factory, expected_type, expected_msg,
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

    key = f"lifecycle-unsettled:{failing_sid}:{expected_gen}:stop_not_known"
    for _ in range(2):
        ledger = _pass(lifecycle, store)
        assert key in ledger["desk"]

    assert external.stops == ["ses_next_after_raise"]
    assert _row(store, "ses_next_after_raise")["live_state"] == "stopped"

    rows = _desk_items(store, key)
    assert len(rows) == 1
    assert (rows[0]["sender"], rows[0]["to"], rows[0]["kind"]) == (
        "job:oc-lifecycle", "role:desk", "ask",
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

    key = "lifecycle-unsettled:ses_oc_fail:None:stop_not_known"
    assert key in ledger["desk"]
    rows = _desk_items(store, key)
    assert len(rows) == 1
    assert (rows[0]["sender"], rows[0]["to"], rows[0]["kind"]) == (
        "job:oc-lifecycle", "role:desk", "ask",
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
