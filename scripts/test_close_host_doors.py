"""The replacement stop/resume doors; removed park and timer tests leave with their code."""
from __future__ import annotations

import pytest
from types import SimpleNamespace

import oc_backend
import oc_claude_restart
import oc_seat
import oc_standing
import engine.state as state
from engine import identity
from engine.state import sessions
from test_lifecycle_mail_wake import (
    MANAGER_ENV, _StopHost, _live, _row, _seed, world,
)


def test_only_one_public_stop_door_remains():
    assert callable(oc_seat.stop_session)
    assert not hasattr(oc_seat, "park_session")
    assert not hasattr(oc_seat, "close_session")


def test_opencode_resume_checks_authority_then_marks_running_without_interrupt(world):
    _seed(world.store, "ses_worker", engine="opencode")
    _seed(world.store, "ses_stopped", engine="opencode", stopped=True)
    interrupts = []
    world.monkeypatch.setattr(
        oc_seat.oc_client, "oc_interrupt", lambda sid: interrupts.append(sid) or (200, {}),
    )
    with pytest.raises(oc_backend.SeatError) as refused:
        oc_seat.resume_session(
            "ses_stopped", store=world.store, env={"OPENCODE_SESSION_ID": "ses_worker"},
        )
    assert refused.value.code == "no_authority"
    assert _row(world.store, "ses_stopped")["live_state"] == "stopped"
    result = oc_seat.resume_session("ses_stopped", store=world.store, env=MANAGER_ENV)
    assert result["live_state"] == "running" and result["changed"] is True
    assert _row(world.store, "ses_stopped")["generation"] is None
    assert interrupts == []


def test_login_watch_does_not_resume_stopped_work(world):
    _seed(world.store, "cc-stopped", stopped=True)
    (world.tmp / "self_cgroup").write_text("0::/system.slice/oc-login-watch.service\n")
    host = _StopHost(world)
    with pytest.raises(oc_backend.SeatError) as refused:
        oc_seat.resume_session(
            "cc-stopped", store=world.store, host=host, env={}, attested_actor=True,
        )
    assert refused.value.code == "session_stopped"
    assert host.calls == []


def test_close_covered_stops_only_running_sessions(world):
    _seed(world.store, "cc-covered")
    _seed(world.store, "cc-already-stopped", stopped=True)
    _live(world, "cc-covered")
    result = oc_claude_restart.close_covered(
        store=world.store, host=_StopHost(world), env=MANAGER_ENV,
    )
    assert result == {"closed": ["cc-covered"], "kept": [], "failed": []}
    assert _row(world.store, "cc-covered")["live_state"] == "stopped"
    assert _row(world.store, "cc-already-stopped")["generation"] == 1


def test_spawn_returns_the_stored_stop_cause_and_touches_activity(world):
    _seed(world.store, "cc-running")
    _seed(world.store, "cc-stopped", stopped=True)
    for sid, expected in (("cc-running", False), ("cc-stopped", True)):
        with world.store.write("state") as tx:
            tx.execute("UPDATE sessions SET drained_generation = NULL, pid = NULL, pid_start = NULL WHERE id = ?", (sid,))
            result = sessions.record_process(
                tx, session=sid, generation=1, pid=91, pid_start=7, spool="/private/output", now=100,
            )
        assert result["updated"] is True and result["stop_requested"] is expected
        assert _row(world.store, sid)["last_activity_at"] == 100


def test_stop_keeps_existing_app_door_admission(world):
    _seed(world.store, "cc-target")
    (world.tmp / "self_cgroup").write_text("0::/system.slice/oc-manager-app.service\n")
    host = _StopHost(world)
    for door in (None, "loopback"):
        with pytest.raises(oc_backend.SeatError) as refused:
            oc_seat.stop_session(
                "cc-target", store=world.store, host=host, env={}, attested_actor=True, door=door,
            )
        assert refused.value.code == "dan_door_required"
    assert _row(world.store, "cc-target")["live_state"] == "running"
    assert host.calls == []


@pytest.mark.parametrize("door", ["cloudflare_access:private", "paired:private"])
def test_stop_accepts_the_existing_dan_doors(world, door):
    _seed(world.store, "cc-target")
    (world.tmp / "self_cgroup").write_text("0::/system.slice/oc-manager-app.service\n")
    result = oc_seat.stop_session(
        "cc-target", store=world.store, host=_StopHost(world),
        env={}, attested_actor=True, door=door,
    )
    assert result["status"] == "stopped" and result["changed"] is True


def test_stop_keeps_non_primary_i3_authority(world):
    caller_env = _seed(world.store, "ses_conductor", engine="opencode", role="conductor")
    _seed(world.store, "cc-worker")
    result = oc_seat.stop_session(
        "cc-worker", store=world.store, host=_StopHost(world), env=caller_env,
    )
    assert result["status"] == "stopped"
    assert _row(world.store, "cc-worker")["live_state"] == "stopped"


def test_lifecycle_recover_starts_and_seats_its_named_stuck_holder(world):
    _seed(world.store, "ses_old", engine="opencode", role="standing", seat="role:inbox")
    (world.tmp / "self_cgroup").write_text("0::/system.slice/oc-lifecycle.service\n")
    with world.store.write("state") as tx:
        msg, _ = state.messages.insert_message(
            tx, key="private-stuck-work", kind="steer", sender="engine", to="role:inbox",
            body="Previously delivered work.", delivery="steer", now=1000,
        )
        tx.execute(
            "UPDATE messages SET state = 'passed', passed_to = 'ses_old', passed_seq = 1, "
            "passed_at = 1000 WHERE id = ?", (msg["id"],),
        )
        tx.execute("UPDATE sessions SET seat_input = ? WHERE id = 'ses_old'", (msg["id"],))

    def start(**kwargs):
        with world.store.write(state.start_write_modules()) as tx:
            result = sessions.start(
                tx, core_row={
                    "id": "ses_new", "engine": "opencode", "role": "standing",
                    "requested_model": "openai/gpt-6.1-sol",
                    "holds_seat": 0, "covered_seq": 0, "close_on_done": 0,
                    "program_kind": "freestanding", "excluded_families": [],
                }, attested_job_start=True, env={}, now=6000,
            )
        return result["session"]

    choice = SimpleNamespace(
        agent=None, model="openai/gpt-6.1-sol", variant="high", ladder=None, rung=None,
    )
    interrupted = []
    world.monkeypatch.setattr(
        oc_seat.oc_client, "oc_interrupt", lambda sid: interrupted.append(sid) or (200, {}),
    )
    result = oc_standing.recover(
        "inbox", replace_holder="ses_old", actor="job:oc-lifecycle", store=world.store,
        env={}, now=6000, choose_seat_fn=lambda *args, **kwargs: choice,
        start_session_fn=start,
    )
    assert result["failed"] is False, result["outcomes"][0].get("message")
    assert result["outcomes"][0]["status"] == "recovered"
    assert _row(world.store, "ses_new")["holds_seat"] == 1
    assert _row(world.store, "ses_old")["live_state"] == "stopped"
    assert interrupted == ["ses_old"]
