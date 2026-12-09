"""oc.sh allocator_agent: covering · starting · overdue · stopped on a fake clock, never two, and the handoff.

Offline: the state directory is a temporary folder, the launcher and the host's liveness are stubs."""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import oc_allocator_agent as agent  # noqa: E402
from engine.seats import Seats  # noqa: E402
from fixtures.w1_fixtures import plant_heartbeat  # noqa: E402

T0 = 1_795_000_000.0
MIN = 60.0
ONE, TWO = "cc-00000001-0000-0000-0000-000000000001", "cc-00000002-0000-0000-0000-000000000002"
THREE = "cc-00000003-0000-0000-0000-000000000003"


def adopt(session=ONE, page="[ap:Z2LHDI]", at=T0):
    """Who holds the allocator is the engine store's (Seats): a handover seats it, never a beat."""
    Seats.open().hand_over("allocator", to=session, page=page, tell=False, now=at)


def alive(_session):
    return True, "alive (ready)"


def dead(_session):
    return False, "the host has no live session (unknown · ownership_unknown)"


def unreadable(_session):
    return None, "host unreadable (connection refused)"


def launcher_for(session):
    calls = []

    def launch(page, title, agent_name, **_options):
        calls.append((page, title, agent_name))
        return session
    return launch, calls


def now_status(state_dir, now, **kw):
    return agent.status(now=now, state=agent.load(state_dir), **kw)


@pytest.fixture(autouse=True)
def _keeper_heartbeat(monkeypatch):
    """Allocator tests check holder/wake state, not keeper absence; plant a fresh beat at each status clock."""
    real_status = agent.status

    def status_with_beat(*, now=None, **kw):
        s = agent.seats()
        try:
            plant_heartbeat(s.store, at=time.time() if now is None else now)
        finally:
            s.store.close()
        return real_status(now=now, **kw)

    monkeypatch.setattr(agent, "status", status_with_beat)


def test_nobody_registered_reads_stopped(tmp_path):
    report = now_status(tmp_path, T0, alive=alive)
    assert report["status"] == "stopped" and agent.EXIT[report["status"]] == 5


def test_an_adopted_allocator_reads_starting_within_its_grace_then_covering(tmp_path):
    """A hand-launched allocator (adopted by a handover) reads starting for its 65 minutes, then covering."""
    adopt(ONE)
    report, warning = agent.beat(ONE, "[ap:Z2LHDI]", 50 * MIN, now=T0, state_dir=tmp_path)
    assert warning is None and report["status"] == "starting" and report["session"] == ONE
    assert now_status(tmp_path, T0 + 30 * MIN, alive=alive)["status"] == "starting"   # within its grace
    assert now_status(tmp_path, T0 + 58 * MIN, alive=alive)["status"] == "starting"
    agent.beat(ONE, "[ap:Z2LHDI]", 50 * MIN, now=T0 + 60 * MIN, state_dir=tmp_path)   # a wake before the due time
    assert now_status(tmp_path, T0 + 90 * MIN, alive=alive)["status"] == "covering"    # past grace, not late


def test_a_missed_wake_reads_overdue_and_the_next_beat_covers_again(tmp_path):
    adopt(ONE)
    agent.beat(ONE, "[ap:Z2LHDI]", 50 * MIN, now=T0, state_dir=tmp_path)
    late = now_status(tmp_path, T0 + 61 * MIN, alive=alive)
    assert late["status"] == "overdue" and agent.EXIT["overdue"] == 4 and "missed by 11 minutes" in late["reason"]
    agent.beat(ONE, "[ap:Z2LHDI]", 50 * MIN, now=T0 + 62 * MIN, state_dir=tmp_path)
    assert now_status(tmp_path, T0 + 90 * MIN, alive=alive)["status"] == "covering"


def test_a_dead_session_reads_overdue_and_an_unreadable_host_changes_nothing(tmp_path):
    adopt(ONE)
    agent.beat(ONE, "[ap:Z2LHDI]", 50 * MIN, now=T0, state_dir=tmp_path)
    gone = now_status(tmp_path, T0 + 5 * MIN, alive=dead)
    assert gone["status"] == "overdue" and "the host has no live session" in gone["reason"]
    unknown = now_status(tmp_path, T0 + 5 * MIN, alive=unreadable)
    # W1-C §5.2 Step 4b (T22/T42a) made an unread host fail closed: health.state is "unknown", which this untouched
    # legacy shim maps to "stopped" (its EXIT table has no "unknown").
    assert unknown["status"] == "stopped" and unknown["alive"] is None and unknown["host"].startswith("host unreadable")


def test_start_reads_starting_through_its_grace_and_covering_after_it(tmp_path):
    launch, calls = launcher_for(ONE)
    report = agent.start("[ap:PAGE01]", now=T0, state_dir=tmp_path, launcher=launch, alive=alive)
    assert report["status"] == "starting" and agent.EXIT["starting"] == 3
    assert calls == [("[ap:PAGE01]", "Allocator-001", "quick-opus55-max")]
    assert now_status(tmp_path, T0 + 30 * MIN, alive=alive)["status"] == "starting"
    agent.beat(ONE, "[ap:PAGE01]", 50 * MIN, now=T0 + 50 * MIN, state_dir=tmp_path)   # its first wake came due
    assert now_status(tmp_path, T0 + 66 * MIN, alive=alive)["status"] == "covering"   # nothing says it missed a wake


def test_never_two_start_refuses_while_another_covers(tmp_path):
    adopt(ONE, at=T0)
    launch, calls = launcher_for(TWO)
    with pytest.raises(ValueError, match="never two allocators"):
        agent.start("[ap:PAGE02]", now=T0 + MIN, state_dir=tmp_path, launcher=launch, alive=alive)
    with pytest.raises(ValueError, match="the current allocator is"):
        agent.start("[ap:PAGE02]", successor_of=TWO, now=T0 + MIN, state_dir=tmp_path, launcher=launch,
                    alive=alive)
    assert calls == []


def test_an_overdue_allocator_may_be_replaced(tmp_path):
    adopt(ONE, at=T0)
    agent.beat(ONE, "[ap:Z2LHDI]", 50 * MIN, now=T0, state_dir=tmp_path)
    launch, _ = launcher_for(TWO)
    report = agent.start("[ap:PAGE02]", now=T0 + 61 * MIN, state_dir=tmp_path, launcher=launch, alive=alive)
    assert report["session"] == TWO and report["title"] == "Allocator-002"
    after, warning = agent.beat(TWO, "[ap:PAGE02]", 50 * MIN, now=T0 + 62 * MIN, state_dir=tmp_path)
    assert warning is None and after["status"] == "starting" and after["session"] == TWO   # the role's missed wake clears


def test_check9_handoff_successor_covers_within_one_wake_and_the_predecessor_is_retired(tmp_path):
    """Check 9: start --successor-of (the handover retires the predecessor), then the successor's first beat."""
    adopt(ONE, at=T0)                                          # Allocator-001, hand-launched
    agent.beat(ONE, "[ap:Z2LHDI]", 50 * MIN, now=T0, state_dir=tmp_path)
    launch, calls = launcher_for(TWO)
    report = agent.start("[ap:PAGE02]", successor_of=ONE, now=T0 + 10 * MIN, state_dir=tmp_path,
                         launcher=launch, alive=alive)
    assert report["status"] == "starting" and report["title"] == "Allocator-002" and calls[0][1] == "Allocator-002"
    assert Seats.open().holds("allocator", ONE).tenure.ended_at == T0 + 10 * MIN   # the handover already retired it
    with pytest.raises(ValueError, match="does not hold the allocator"):
        agent.stop(ONE, now=T0 + 11 * MIN, state_dir=tmp_path)
    assert Seats.open().holder("allocator").session == TWO
    covering, warning = agent.beat(TWO, "[ap:PAGE02]", 50 * MIN, now=T0 + 80 * MIN, state_dir=tmp_path)
    assert warning is None and covering["status"] == "covering" and covering["session"] == TWO
    with pytest.raises(agent.Retired, match="You are retired: Allocator-002 holds the allocator"):
        agent.beat(ONE, "[ap:Z2LHDI]", 50 * MIN, now=T0 + 81 * MIN, state_dir=tmp_path)


@pytest.mark.parametrize("ended", ["stopped", "overdue"])
def test_ar08_a_restart_after_the_adopted_untitled_allocator_001_is_002(tmp_path, ended):
    """AR-08: a hand-launched Allocator-001 (adopted, no title given); a start after it names -002."""
    adopt(ONE, at=T0)
    if ended == "stopped":
        agent.stop(ONE, now=T0 + MIN, state_dir=tmp_path)
    else:
        agent.beat(ONE, "[ap:Z2LHDI]", 50 * MIN, now=T0, state_dir=tmp_path)   # its wake is missed from T0+61
    launch, calls = launcher_for(TWO)
    report = agent.start("[ap:PAGE02]", now=T0 + 61 * MIN, state_dir=tmp_path, launcher=launch, alive=alive)
    assert report["title"] == "Allocator-002" and calls[0][1] == "Allocator-002"


def test_ar08_handoffs_from_the_adopted_untitled_allocator_001_number_002_then_003(tmp_path):
    adopt(ONE, at=T0)
    titles = []
    for at, (old, new) in enumerate(((ONE, TWO), (TWO, THREE)), start=1):
        launch, calls = launcher_for(new)
        agent.start(f"[ap:PAGE0{at + 1}]", successor_of=old, now=T0 + at * 20 * MIN, state_dir=tmp_path,
                    launcher=launch, alive=alive)
        agent.beat(new, f"[ap:PAGE0{at + 1}]", 50 * MIN, now=T0 + (at * 20 + 5) * MIN, state_dir=tmp_path)
        titles.append(calls[0][1])
    assert titles == ["Allocator-002", "Allocator-003"]


def test_ar03_the_job_pages_handoff_command_walks_through_the_cli(tmp_path, monkeypatch, capsys):
    """AR-03: the Handoff's `start --page "[ap:NEW]" --successor-of ‹your id›`, then its stand-down, as written."""
    from engine.seats import handover

    monkeypatch.setattr(agent, "STATE_DIR", tmp_path)
    adopt(ONE, at=time.time())
    launch, calls = launcher_for(TWO)

    def start(_starter, _role, page, title, agent_name, *, explicit):
        return launch(page, title, agent_name)
    monkeypatch.setattr(handover.RealStarter, "start", start)
    assert agent.main(["beat", "--session", ONE, "--page", "[ap:Z2LHDI]", "--next", "50m"]) == 0
    assert agent.main(["start", "--page", "[ap:NEW]", "--successor-of", ONE]) == 0
    assert calls == [("[ap:NEW]", "Allocator-002", "quick-opus55-max")]
    assert "starting · Allocator-002 (role:allocator) · " + TWO + " · page [ap:NEW]" in capsys.readouterr().out
    assert agent.main(["stop", "--session", ONE]) == 2   # the handover already retired it: nothing to stop


def test_stopping_the_current_allocator_reads_stopped(tmp_path):
    adopt(ONE)
    assert agent.stop(ONE, now=T0 + MIN, state_dir=tmp_path)["status"] == "stopped"
    with pytest.raises(ValueError, match="does not hold the allocator"):
        agent.stop(TWO, now=T0 + MIN, state_dir=tmp_path)


@pytest.mark.parametrize("text,seconds", [("50m", 3000), ("15m", 900), ("1h", 3600), ("1h30m", 5400), ("45", 2700)])
def test_next_wake_durations(text, seconds):
    assert agent.duration(text) == seconds


def test_a_bad_duration_is_refused():
    with pytest.raises(ValueError):
        agent.duration("soon")


def test_the_command_prints_status_and_exits_with_its_code(tmp_path, monkeypatch, capsys):
    assert agent.main(["status", "--no-host"]) == 5
    adopt(ONE, at=time.time())
    assert agent.main(["beat", "--session", ONE, "--page", "[ap:Z2LHDI]", "--next", "50m"]) == 0
    capsys.readouterr()
    assert agent.main(["status", "--json", "--no-host"]) == 3   # starting exits 3 (EXIT)
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "starting" and report["session"] == ONE and report["page"] == "[ap:Z2LHDI]"


def test_successor_picks_an_opencode_seat_with_claude_at_its_wall(tmp_path, monkeypatch, capsys):
    import oc_seat_posture as posture

    monkeypatch.delenv("OC_SEAT_POSTURE", raising=False)
    monkeypatch.setattr(posture, "read_bands", lambda: ({"claude": "wall", "chatgpt": "cold"}, "14:19 UTC", None))
    monkeypatch.setattr(posture, "read_ladders", lambda: ({"allocator_agent": {
        "preferred": ["opus55-max", "fable52-max"], "last_resort": ["sol62-high"]}}, posture.LADDERS_PAGE))
    launch, calls = launcher_for("ses_allocator000002")
    adopt(ONE, page="[ap:PAGE01]", at=T0)
    out = agent.start("[ap:PAGE02]", successor_of=ONE, now=T0 + MIN, state_dir=tmp_path, launcher=launch, alive=alive)
    assert out["session"] == "ses_allocator000002" and out["agent"] == "quick-sol62-high"
    assert calls == [("[ap:PAGE02]", "Allocator-002", "quick-sol62-high")]
    said = capsys.readouterr().out.splitlines()
    assert len(said) == 1 and "fable52-max (claude wall)" in said[0]


@pytest.mark.parametrize("session", [ONE, "ses_allocator000002"])
def test_the_real_starter_recognizes_both_runtime_receipts(monkeypatch, session):
    """Seats' one starter (handover.RealStarter.start, what `oc.sh seat quick` answers) reads either receipt."""
    import subprocess
    from types import SimpleNamespace

    import oc_receipt
    from engine.seats import load
    from engine.seats.handover import RealStarter

    def run(command, **kw):
        assert command[2:6] == ["seat", "quick", "--agent", "quick-sol62-high"]
        assert "--json" in command
        assert kw["env"]["OC_SEAT_POSTURE"] == "off"
        receipt = oc_receipt.format_receipt(oc_receipt.build_receipt(
            "ok", session=session, socket="[ap:PAGE01]", agent="quick-sol62-high",
            allocation="created", ignited=True))
        return SimpleNamespace(stdout=f"⚡ QUICK WORKER {session}\n{receipt}\n", stderr="", returncode=0)

    monkeypatch.setattr(subprocess, "run", run)
    assert RealStarter().start(load().role("allocator"), "[ap:PAGE01]", "Allocator-001", "quick-sol62-high",
                               explicit=False) == session
