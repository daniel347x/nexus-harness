"""The keeper (spec [ap:D0GOY0] §5, §13.2, §14.2, §16; S-B): one pass in its order with its heartbeat, every role
unknown when the keeper is silent, recovery on proof only (once per 30 minutes, a second failure to the primary at once,
unknown liveness decides nothing, readiness first at boot), the batch to the adopted primary when Workflowy is
unreadable (B0125), a pending intent released only when its session is gone, the watch's coverage notices, the
housekeeping, and the unit the installer would write."""
from __future__ import annotations

import atexit
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

import pytest

from engine.door import Door
from engine.keeper import Keeper
from engine.seats import clock, health, queue, recover
from engine.store import FILE_NAME, Store
from test_engine_seats import A, B, C, FakeBackend, FakeStarter, wired

T0 = 1_800_000_000.0
M = 60.0
P = "cc-pppppppp-0000-0000-0000-000000000009"
_LIVE_INBOX_STATE_DIR = (
    Path(os.environ.get("XDG_STATE_HOME") or (Path.home() / ".local/state"))
    / "opencode-companion" / "inbox-agent"
).resolve()


def _isolate_inbox_state(monkeypatch, state_dir: Path | None = None) -> Path:
    """Keep oc_inbox_agent.log_event off the live inbox log even when a helper is invoked outside scripts/conftest.py.

    Reuses conftest._private_standing_agent_state when ia.STATE_DIR already points to a private test folder; otherwise
    redirects ia.STATE_DIR to a private temp directory (cleaned up on process exit) and returns it so callers also pass
    state_dir explicitly to oc_inbox_agent.ring."""
    import oc_inbox_agent as ia
    if state_dir is not None:
        target = Path(state_dir)
    else:
        current = Path(ia.STATE_DIR).resolve()
        if current != _LIVE_INBOX_STATE_DIR:
            target = Path(ia.STATE_DIR)
        else:
            target = Path(tempfile.mkdtemp(prefix="test-engine-keeper-inbox-"))
            atexit.register(shutil.rmtree, target, True)
    monkeypatch.setattr(ia, "STATE_DIR", target)
    return target


def memory_feeds() -> dict:
    """Meta's feeds, in memory: no keeper test reads the live Catalog, OpenCode's list or the write journal."""
    from engine.meta.feeds import MemoryClaude, MemoryJournal, MemoryOpenCode, MemoryRecords
    return {"claude": MemoryClaude(), "opencode": MemoryOpenCode(), "journal": MemoryJournal(),
            "records": MemoryRecords()}


def keeper(s, **world) -> Keeper:
    """A keeper whose world is fake: ready at once, every session alive and no family at its wall unless a test says
    otherwise (no test reads the live host, OpenCode or the posture)."""
    world.setdefault("meta", {"feeds": memory_feeds()})
    world["meta"].setdefault("snapshot", lambda: (None, []))
    world.setdefault("ready", lambda: None)
    world.setdefault("gone", lambda session: False)
    seats = world.setdefault("seats", {})
    seats["recover"] = {"alive": lambda session: (True, "alive", None), "wall": lambda *a: None,
                        **seats.get("recover", {})}
    seats.setdefault("holder_live", lambda session: True)   # a fake world's holders are live: no unknown notices
    return Keeper(s.store, s, boot_at=None, world=world)


def alive_map(states: dict):
    return lambda session: (states.get(session, True), "its OpenCode session is gone" if states.get(session) is False
                            else "alive", None)


def test_a_pass_runs_in_order_writes_its_heartbeat_and_a_failing_part_never_stops_the_rest(monkeypatch):
    s, backend = wired()
    seen: list[str] = []
    real_settle, real_step, real_hk = Keeper._settle, s.step, Keeper._housekeeping
    monkeypatch.setattr(Keeper, "_settle", lambda self, now: seen.append("intents") or real_settle(self, now))
    monkeypatch.setattr(s, "step", lambda *a, **k: seen.append("seats") or real_step(*a, **k))
    monkeypatch.setattr(Keeper, "_housekeeping", lambda self, now: seen.append("housekeeping") or real_hk(self, now))
    from engine.switchboard import Switchboard
    monkeypatch.setattr(Switchboard, "step", lambda self, now=None, world=None: seen.append("switchboard") or
                        {"did": [], "errors": []})
    monkeypatch.setattr(Switchboard, "housekeeping", lambda self, now=None: "")
    from engine.meta import Meta
    real_meta = Meta.step
    monkeypatch.setattr(Meta, "step", lambda self, now=None: seen.append("meta") or real_meta(self, now))
    k = keeper(s)
    first = k.run_pass(T0)
    beat = k.heartbeat()
    assert seen == ["intents", "meta", "switchboard", "seats", "housekeeping"] and first["pass"] == 1   # Meta first
    assert (beat["pass"], beat["started_at"]) == (1, T0) and beat["ended_at"] >= T0
    # E3.2 runs each quiet hourly piece in its own pass; once all finish, later passes inside the hour skip housekeeping
    for step_i in range(1, len(k._hk_slots) + 2):
        k.run_pass(T0 + step_i * 5)
    seen.clear()
    k.run_pass(T0 + 120)
    assert seen == ["intents", "meta", "switchboard", "seats"] and k.heartbeat()["pass"] == len(k._hk_slots) + 3
    monkeypatch.setattr(clock, "nudge", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("queue unreadable")))
    s.hand_over("inbox", to=A, now=T0)
    s.hand_over("allocator", to=B, now=T0)
    report = k.run_pass(T0 + 60 * M)
    # E2 adds the watch's items nudge through the same registry; a broken nudge reports both affected roles.
    assert report["errors"]["seats"] == ["inbox:undisposed: RuntimeError: queue unreadable",
                                        "watch:items: RuntimeError: queue unreadable"]
    assert any("allocator:wake" in line for line in report["steps"]["seats"])   # the other roles ran
    assert Keeper(s.store, s, boot_at=None, world={"meta": {"feeds": memory_feeds()}}).number == len(k._hk_slots) + 4


def test_the_capture_context_names_the_pass_its_step_and_its_workflowy_deadline_mid_pass(monkeypatch):
    """What a capture of a hung keeper reads of the keeper itself ([ap:16HJLP]; engine.capture's Python view): the pass,
    the step it is in and that pass's Workflowy deadline as it stands, read without a lock (a capture may interrupt a
    pass holding one), and no step or deadline between passes."""
    from engine.meta import Meta
    from workflowy_invocation import current_pass_deadline
    s, _ = wired()
    k = keeper(s)
    seen: dict = {}
    real = Meta.step

    def meta_step(self, now=None):
        current_pass_deadline().expire("node read")          # a call of this pass missed its answer
        seen["mid"] = k.capture_context()
        return real(self, now)
    monkeypatch.setattr(Meta, "step", meta_step)
    k.run_pass(T0)
    mid = seen["mid"]
    assert (mid["pass"], mid["step"], mid["pass_started_at"]) == (1, "meta", T0)
    assert mid["workflowy"]["per_call"] == 25.0 and mid["workflowy"]["total"] == 60.0
    assert mid["workflowy"]["first_miss"] == "no answer to node read within 25 s" and mid["workflowy"]["misses"] == 1
    assert mid["workflowy"]["waiting_calls"] == 0 and 0 <= mid["workflowy"]["spent"] < 1
    after = k.capture_context()
    assert (after["pass"], after["step"], after["workflowy"]) == (1, None, None)


def test_a_keeper_silent_five_minutes_makes_every_role_unknown_and_programs_reach_the_primary():
    s, _ = wired()
    s.hand_over("inbox", to=A, now=T0)
    assert s.health("inbox", now=T0 + M).state == "unknown" and "not recorded a heartbeat" in s.health(
        "inbox", now=T0 + M).reason                                     # W5: an absent beat reads unknown, never starting
    keeper(s).run_pass(T0 + 2 * M)
    assert s.health("inbox", now=T0 + 6 * M).state == "starting"
    late = s.health("inbox", now=T0 + 8 * M)
    assert late.state == "unknown" and "keeper has not run since" in late.reason
    assert s.resolve("manager", inbox_health=late.state).role == "primary"


def test_recovery_hands_a_holder_proved_gone_over_once_and_tells_the_primary_in_the_next_batch():
    s, backend = wired()
    s.hand_over("inbox", to=A, page="[ap:INBOXA]", now=T0)
    s.hand_over("allocator", to=B, page="[ap:ALLOCB]", now=T0)
    starter = FakeStarter(C)
    k = keeper(s, seats={"recover": {"alive": alive_map({B: False}), "wall": lambda *a: None, "starter": starter}})
    report = k.run_pass(T0 + 70 * M)
    assert s.holder("allocator").session == C and s.holder("allocator").title == "Allocator-002"
    assert [r["outcome"] for r in recover.attempts(s.store, "allocator")] == ["recovered"]
    told = [i for i in queue.read(s.store, "inbox")["items"].values() if i.get("sender") == "Standing seats"]
    assert len(told) == 1 and told[0]["state"] == "held" and "The allocator was recovered" in told[0]["summary"]
    assert any("recovered: Allocator-002" in line for line in report["steps"]["seats"])
    k.run_pass(T0 + 72 * M)                                                   # alive now: nothing more
    assert len(starter.starts) == 1


def test_a_second_failure_inside_30_minutes_and_a_failed_start_go_to_the_primary_at_once():
    s, backend = wired()
    s.hand_over("primary", to=P, title="Manager-Session-341", ending="adopted", tell=False, now=T0)
    s.hand_over("allocator", to=B, now=T0)
    dead = {B: False}
    k = keeper(s, seats={"recover": {"alive": alive_map(dead), "wall": lambda *a: None,
                                     "starter": FakeStarter(C)}})
    k.run_pass(T0 + M)
    dead[C] = False                                                           # the successor dies too, 10 min later
    k.next_recovery = 0
    k.run_pass(T0 + 11 * M)
    k.next_recovery = 0
    k.run_pass(T0 + 12 * M)                                                   # told once, not every pass
    to_primary = [m for m in backend.sent if m["session"] == P and "could not be kept" in m["message"]]
    assert len(to_primary) == 1 and "already tried to recover it" in to_primary[0]["message"]
    assert s.holder("allocator").session == C                                 # left to the Manager inside the window
    failing, backend2 = wired()
    failing.hand_over("primary", to=P, title="Manager-Session-341", ending="adopted", tell=False, now=T0)
    failing.hand_over("allocator", to=B, now=T0)
    keeper(failing, seats={"recover": {"alive": alive_map({B: False}), "wall": lambda *a: None,
                                       "starter": FakeStarter(fail=True)}}).run_pass(T0 + M)
    assert failing.holder("allocator").session == B                           # the old tenure stands
    assert [r["outcome"] for r in recover.attempts(failing.store, "allocator")] == ["failed"]
    assert len([m for m in backend2.sent if m["session"] == P and "could not be recovered" in m["message"]]) == 1


def test_unknown_liveness_decides_nothing_a_stood_down_role_is_left_alone_and_recovery_waits_for_readiness():
    s, backend = wired()
    s.hand_over("allocator", to=B, now=T0)
    s.hand_over("inbox", to=A, now=T0)
    s.stand_down("inbox", now=T0 + M)
    unknown = lambda session: (None, "host unreadable (TimeoutError)", None)  # noqa: E731
    starter = FakeStarter(C)
    keeper(s, seats={"recover": {"alive": unknown, "wall": lambda *a: None, "starter": starter}}).run_pass(T0 + 2 * M)
    assert starter.starts == [] and recover.attempts(s.store, "allocator") == []
    gone = alive_map({A: False, B: False})
    waiting = keeper(s, ready=lambda: "no Workflowy tab is connected",
                     seats={"recover": {"alive": gone, "wall": lambda *a: None, "starter": starter}})
    report = waiting.run_pass(T0 + 3 * M)
    assert starter.starts == [] and report["steps"]["recovery"] == ["recovery waits: no Workflowy tab is connected"]
    waiting.world["ready"] = lambda: None
    waiting.next_ready = 0
    waiting.run_pass(T0 + 4 * M)
    assert [st[0] for st in starter.starts] == ["allocator"]                  # the stood-down inbox is left alone


def test_b0125_workflowy_unreadable_at_send_the_batch_still_reaches_the_adopted_primary():
    s, backend = wired()
    s.hand_over("inbox", to=A, now=T0)
    s.hand_over("primary", to=P, title="Manager-Session-341", ending="adopted", tell=False, now=T0)
    queue.admit(s.store, "inbox", {"state": "urgent", "held_at": T0, "sender": "[ap:EU5RD2]",
                                   "summary": "finished, Result ready"}, now=T0)

    def unreadable(seats):
        import oc_managers
        oc_managers.read_pages = None   # never reached: adopt_primary's own fallback is what this test proves
        raise RuntimeError("the Manager Sessions Dock could not be read")
    k = keeper(s, seats={"batch": {"primary": unreadable, "log": lambda event, **f: None, "publisher": lambda: None,
                                   "reader": lambda c, m: ("not yet", "")}})
    k.run_pass(T0 + 5)
    k.run_pass(T0 + 10)
    assert [m["session"] for m in backend.sent] == [P] and "B0001" in backend.sent[0]["message"]


def test_a_pending_intent_is_settled_by_its_message_id_and_released_only_when_its_session_is_gone():
    s, backend = wired()
    with s.store.once("wake:x") as act:
        act.intend({"session": A, "backend": "claude", "message_id": "m-lost", "message": "hello", "when": "idle"})
    keeper(s).run_pass(T0)                                                    # a minute not yet passed: left alone
    assert [p.key for p in s.store.intents_pending()] == ["wake:x"]
    alive = keeper(s, gone=lambda session: False)
    alive.run_pass(T0)
    assert [p.key for p in s.store.intents_pending()] == ["wake:x"]           # no trace, but the session lives: kept
    gone = keeper(s, gone=lambda session: session == A)
    report = gone.run_pass(T0)
    assert s.store.intents_pending() == [] and "released" in report["steps"]["intents"][0]


def test_the_watch_coverage_notice_goes_to_the_primary_once_per_change_a_covered_handover_sends_nothing_and_ack():
    s, backend = wired()
    s.hand_over("primary", to=P, title="Manager-Session-341", ending="adopted", tell=False, now=T0)
    s.hand_over("inbox", to=A, now=T0)
    clock.record_done(s.store, "watch", "check-in", next_at=T0 + 50 * M, now=T0)
    k = keeper(s)
    k.run_pass(T0 + M)
    assert health.coverage(s.store)["revision"] == 1 and backend.sent == []   # first look, covering: nothing owed
    s.hand_over("inbox", to=B, now=T0 + 2 * M)                              # a covered handover
    k.run_pass(T0 + 3 * M)
    assert health.coverage(s.store)["revision"] == 1 and [m["session"] for m in backend.sent] == [A]
    backend.busy.add(B)
    k.run_pass(T0 + 61 * M)                                                  # the check-in late: not covering
    notices = [m for m in backend.sent if "WATCH COVERAGE NOTICE" in m["message"]]
    assert len(notices) == 1 and notices[0]["session"] == P and "Revision 2;" in notices[0]["message"]
    k.run_pass(T0 + 62 * M)
    assert len([m for m in backend.sent if "WATCH COVERAGE NOTICE" in m["message"]]) == 1
    with pytest.raises(health.clock.Refused):
        health.acknowledge(s, 2, session=A)
    assert health.acknowledge(s, 1, session=P)["acknowledged"] is False
    assert health.acknowledge(s, 2, session=P)["acknowledged"] is True


def test_housekeeping_prunes_what_is_closed_and_older_than_seven_days_and_keeps_what_is_open():
    s, _ = wired()
    old, new = T0 - 8 * 86400, T0 - 86400
    with queue.edit(s.store, "inbox") as doc:
        doc["items"] = {"1": {"n": 1, "state": "relayed", "at": old, "settled_at": old},
                        "2": {"n": 2, "state": "held", "at": old}, "3": {"n": 3, "state": "relayed", "at": new}}
        doc["batches"] = {"B0001": {"id": "B0001", "state": "answered", "created_at": old},
                          "B0002": {"id": "B0002", "state": "sent", "created_at": old}}
    said = s.housekeeping(T0)
    doc = queue.read(s.store, "inbox")
    assert sorted(doc["items"]) == ["2", "3"] and sorted(doc["batches"]) == ["B0002"] and "2 closed row" in said


def test_the_installer_writes_a_system_unit_that_runs_the_keeper_and_restarts_it_never_starting_it_itself():
    import oc_engine
    text = oc_engine.unit_text(user="dan", home="/home/dan")
    assert "User=dan" in text and "Environment=HOME=/home/dan" in text and "Restart=always" in text
    canonical = oc_engine.stable_entry("scripts/oc.sh", origin=oc_engine.__file__)
    assert f'ExecStart=/bin/bash "{canonical}" engine run' in text and "@" not in text
    assert "/var/lib/opencode-companion/runtime" not in text
    assert "WantedBy=multi-user.target" in text
    commands = oc_engine.install_commands()
    assert ["sudo", "-n", "systemctl", "enable", "oc-engine.service"] in commands
    keeper = [c for c in commands if not any(timer in word for word in c for timer in ("oc-engine-check",
                                                                                     "oc-engine-daily"))]   # timers aside
    assert not any("start" in c or "--now" in c for c in keeper)
    import oc_tripwire
    assert "oc-engine" in oc_tripwire.DEFAULT_TIMERS["system"]               # a tripwire halt freezes it


def _snapshot_manifest(tmp_path, *, commit="d" * 40, checkout=None):
    """A bound snapshot directory (its manifest as materialization writes it) and its canonical checkout."""
    snap = tmp_path / "runtime" / "opencode-companion" / commit
    (snap / "scripts").mkdir(parents=True)
    checkout = checkout or (tmp_path / "canonical checkout")
    (checkout / "scripts").mkdir(parents=True)
    (snap / ".published-source.json").write_text(json.dumps({
        "schema": 1, "repository": "opencode-companion", "remote": "origin", "branch": "main",
        "commit": commit, "tree": "e" * 40, "root": str(snap), "checkout": str(checkout),
    }), encoding="utf-8")
    return snap, checkout, commit


def test_unit_text_from_a_snapshot_names_the_canonical_stable_entry(monkeypatch, tmp_path):
    """A unit rendered inside a published snapshot still launches the canonical checkout's oc.sh, never the snapshot."""
    import oc_engine
    snap, checkout, _ = _snapshot_manifest(tmp_path)
    monkeypatch.setattr(oc_engine, "__file__", str(snap / "scripts" / "oc_engine.py"))
    text = oc_engine.unit_text(user="dan", home="/home/dan")
    assert f'ExecStart=/bin/bash "{checkout}/scripts/oc.sh" engine run' in text
    assert f"Documentation=file:{checkout}/docs/REFERENCE.md" in text
    assert str(snap) not in text and "/var/lib/opencode-companion/runtime" not in text


def test_the_running_keeper_writes_its_startup_source_into_the_existing_heartbeat_steps(monkeypatch, tmp_path, capsys):
    """SourceKeeper adds one `source` key to the heartbeat's existing steps JSON — no schema change, no new column."""
    import oc_engine
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path / "engine"))
    source = {"schema": 1, "repository": "opencode-companion", "remote": "origin", "branch": "main",
              "commit": "a" * 40, "tree": "b" * 40,
              "root": "/var/lib/opencode-companion/runtime/opencode-companion/" + "a" * 40,
              "checkout": "/mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion"}
    monkeypatch.setattr(oc_engine, "identity_from_file", lambda _path: source)
    from engine import capture
    monkeypatch.setattr(capture, "arm", lambda **_: {"armed": True, "signal": "SIGUSR2", "spool": "x",
                                                      "python_view": True, "error": None})
    monkeypatch.setattr(capture, "arm_words", lambda _armed: "capture armed")
    seen = {}

    def run(self, *, passes=None, sleep=None, out=None):
        seen["keeper"] = self
        self._beat(T0, T0, {"pass": 1, "steps": {"housekeeping": ["closed 2 rows"]}, "errors": {}})
    monkeypatch.setattr(Keeper, "run", run)
    assert oc_engine.main(["run", "--passes", "1"]) == 0
    assert isinstance(seen["keeper"], Keeper)
    beat = Keeper(Store.open(), boot_at=None).heartbeat()
    assert beat["steps"]["source"] == source                  # the source rides the existing steps JSON
    assert beat["steps"]["housekeeping"] == ["closed 2 rows"]
    assert "source" not in beat                               # the heartbeat table's columns are untouched


def _live_engine_process(commit):
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)",
                             f"/var/lib/opencode-companion/runtime/opencode-companion/{commit}/scripts/oc_engine.py"])


def test_engine_status_and_restart_report_the_verified_source(monkeypatch, capsys):
    """status cross-checks the heartbeat against the live MainPID cmdline; restart reports what the new process says."""
    import oc_engine
    from engine import store as store_mod
    commit = "f" * 40
    live = _live_engine_process(commit)
    try:
        beat = {"pass": 7, "started_at": time.time(), "ended_at": time.time(), "pid": live.pid,
                "steps": {"source": {"schema": 1, "commit": commit}, "seats": ["holder unchanged"]}, "errors": {}}

        class FakeStore:
            def __enter__(self):
                return object()
            def __exit__(self, *_):
                return False

        monkeypatch.setattr(store_mod.Store, "open", classmethod(lambda cls, path=None: FakeStore()))
        monkeypatch.setattr(Keeper, "heartbeat", lambda self: json.loads(json.dumps(beat)))
        monkeypatch.setattr(oc_engine, "unit_state", lambda name=None: {
            "main_pid": live.pid, "installed": True, "enabled": "enabled", "active": "active", "frozen": False})
        monkeypatch.setattr(oc_engine, "recall", lambda: {})
        monkeypatch.setattr(oc_engine, "last_daily", lambda: None)
        assert oc_engine.main(["status", "--json"]) == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["source"]["commit"] == commit and payload["source"]["live"] == commit
        assert payload["source"]["agree"] is True
        assert payload["heartbeat"]["source"]["commit"] == commit
        assert "source" not in payload["heartbeat"]["steps"]       # status lifts it out of the steps it prints

        captured = {"outcome": "failed", "failure": "test double", "facts": {"unit": {"main_pid": 1}}}
        monkeypatch.setattr(oc_engine, "capture_keeper", lambda *a, **k: captured)
        from engine import capture
        monkeypatch.setattr(capture, "record", lambda *a, **k: None)
        monkeypatch.setattr(oc_engine, "identity_from_file", lambda _path: {"commit": commit})
        monkeypatch.setattr(oc_engine, "heartbeat_source", lambda **_: {"schema": 1, "commit": commit})
        monkeypatch.setattr(oc_engine, "unit_state", lambda name=None: {"main_pid": live.pid})
        result = oc_engine.restart(run=lambda *a, **k: subprocess.CompletedProcess(["sudo"], 0, "", ""), confirm=1.0)
        source = result["restart"]["source"]
        assert (source["confirmed"], source["commit"], source["live"], source["replaced"]) == (True, commit, commit, True)
        assert f"Source: heartbeat {commit[:8]} · the MainPID's cmdline {commit[:8]}" in oc_engine.restart_words(result)
    finally:
        live.terminate()
        live.wait(timeout=5)


def test_meta_looks_first_and_records_what_it_sees_in_the_one_journal():
    s, _ = wired()
    feeds = memory_feeds()
    sid = "cc-55555555-0000-0000-0000-000000000005"
    k = keeper(s, meta={"feeds": feeds})
    k.run_pass(T0 - 5)                                                        # the first look: the baseline
    feeds["claude"].put({"id": sid, "title": "[ap:PROG01]-001 · Demo", "program": "[ap:PROG01]", "busy": True,
                         "created": T0, "labels": {}, "role": "seat"})
    report = k.run_pass(T0)
    assert report["steps"]["meta"] == ["observed 1 seat.started"] and "meta" not in report["errors"]
    assert [(e["kind"], e["module"], e["session"]) for e in s.store.events()] == [("seat.started", "meta", sid)]
    feeds["claude"].changes = lambda *a: (_ for _ in ()).throw(ConnectionError("down"))
    report = k.run_pass(T0 + 5)                                               # a silent feed: reported, the pass goes on
    assert report["errors"]["meta"][0].startswith("claude: ConnectionError") and "seats" not in report["errors"]


# ---------------------------------------------------------------------------------------------- RT: the real path

PROG = "[ap:DEMO01]"
COND = "cc-c0dc0000-0000-4000-8000-000000000042"
IDLE_ON_A_BACKGROUND_TASK = {"owner": "host", "state": "ready", "generation": 3, "last_input_uuid": "u1",
                             "native_session_state": "idle", "background_tasks": {"b1": {}},
                             "native_state_required": True}   # the host's record of a turn ended on a background task


def scripted_host(record: dict):
    """The host's Catalog in memory, its session's card written the production way (P3 [ap:Y1I5DT] E2.1: Meta reads
    ``card/1``, never a phase). The card is ``claude_headless.card_writer.claude_card`` over the record a test scripts
    (one turn idle on its background tasks reads waiting, its archive gone), laid under the card the double writes; a
    turn in progress — the double's ``busy``, the test's "its turn is running" — reads running; a turn end the record
    cannot state (an error its receipt carried) is scripted on the double's card (``records[sid]``: its ``phase``, its
    ``error`` as the card's fault), the host's own writer's job. The receipt stamps its inputs carry are still the
    host's (``take_input``)."""
    from claude_headless.card_writer import claude_card
    from engine.meta.feeds import MemoryClaude, double_card
    scripted = dict(record)

    class ScriptedHost(MemoryClaude):
        def _row(self, card):
            body = {k: v for k, v in card.items() if k != "_v"}
            held = {**scripted, **body, "execution_id": card["id"]}   # its record, the card's own written facts over
            state = self.records.get(card["id"]) or {}
            if card.get("busy"):                              # a turn in progress: the card says so
                card1 = double_card(card["id"], "claude", "running", owner=held.get("owner"), identity=held)
            elif state.get("phase"):                          # its scripted turn end (an error its receipt carried)
                card1 = double_card(card["id"], "claude", state["phase"], owner=held.get("owner"),
                                    labels=held.get("labels"), identity=held, error=state.get("error"))
            else:                                             # the host's own writer over its record
                card1 = claude_card(held, live=(int(held.get("owner") in ("host", "draining")), None, 0, None))
            return {**body, "card1": card1, "card": {**body, "card1": card1}, "version": card["_v"],
                    "record_rowid": card["_v"], "session_rowid": card["_v"],
                    "resident": 0 if held.get("owner") == "gone" else 1, "settled_at": None}
    return ScriptedHost()


# a receipt's result as the host classified it (supervision.classify_result): a turn that ended cleanly
CLEAN = {"subtype": "success", "is_error": False, "terminal_reason": "completed", "result": "Leg 2 runs; I wait on it.",
         "category": "turn_receipt", "handler": "retain", "terminal_error": False}


def turn_receipt(*results: dict, mid: str = "u2") -> dict:
    """An input's receipt once its turn has ended: completed, with its results (oldest first)."""
    return {"message_uuid": mid, "completed": True, "status": "completed", "results": [dict(r) for r in results]}


def a_conductor_on_a_background_task(monkeypatch, start: float, *, again=None, state_dir: Path | None = None):
    """A keeper process on a memory store with a real Switchboard: one watched Conductor started on its launch, whose
    turn ends idle on a background task (the host's record), decided after the handover grace; every ring through the
    inbox's real ring. ``again()``: runs between two passes of the same keeper (a table changed under it), then a
    second turn end follows a Manager's steer the same way. → (seats, keeper, rings)."""
    import oc_inbox_agent as ia
    from engine.switchboard import watches as W
    from test_engine_watches import CLAUDE, QUICK, card, row
    s, _ = wired()
    inbox_dir = _isolate_inbox_state(monkeypatch, state_dir)
    monkeypatch.setattr(ia, "seats", lambda: s)
    s.hand_over("inbox", to=A, now=start - 3600)
    s.hand_over("primary", to=P, title="Manager-Session-346", ending="adopted", tell=False, now=start - 3600)
    feeds = {**memory_feeds(), "claude": scripted_host(IDLE_ON_A_BACKGROUND_TASK)}
    feeds["records"].roots[PROG] = {"name": f"{PROG} ⚡ QUICK · Demo #prog", "note": QUICK.format(state="working", more=""),
                                    "id": "root-demo", "registry": [row(1, COND)], "children": []}
    rings: list = []
    k = keeper(s, meta={"feeds": feeds},
               switchboard={"ring": lambda w, r, now: rings.append(r) or ia.ring(
                                w, r, now=now, state_dir=inbox_dir, words=lambda t: (0, "")),
                            "settle": lambda now: {}, "restarts": lambda: [],
                            "stall": lambda target, now: {"stalled": False, "why": "active"}})
    k.run_pass(start - 20)                                    # the process's first pass: its table read, Meta's cursors
    W.register(s.store, key="DEMO01", target=COND, program=PROG, conductor=True, by="oc.sh quick", now=start - 15)
    host = feeds["claude"]
    host.receipts[(COND, "u1")] = {"stamp": CLAUDE["launch"]}
    host.put(card(COND, PROG, start - 10, busy=True, last_input_uuid="u1"))
    feeds["journal"].append({"kind": "edit", "outcome": "accepted", "target": "root-demo", "parent": None})
    k.run_pass(start)                                         # it started on its launch
    host.put({**host.session(COND), "busy": False})           # its turn ends: idle, one background task running
    k.run_pass(start + 60)
    k.run_pass(start + 60 + W.HANDOVER_GRACE + 1)             # a Conductor's turn end waits out the handover grace
    if again is not None:
        again()
        host.take_input(COND, "u2", CLAUDE["fork's steer"], busy=True)
        k.run_pass(start + 600)
        host.put({**host.session(COND), "busy": False})       # it acknowledged, and waits on its background task again
        k.run_pass(start + 660)
        k.run_pass(start + 660 + W.HANDOVER_GRACE + 1)
    return s, k, rings


def test_a_conductor_waiting_on_a_background_task_is_logged_by_a_real_keeper_and_said_as_waiting_if_its_table_fails(
        tmp_path, monkeypatch):
    """RT ([ap:5IBD5M], [ap:S6NTTA]) through the real path ([ap:RVDI86]): a real keeper pass, a real Switchboard, the
    shipped table, a host record idle on a background task. It is seat.waiting, logged and never rung, and stays so
    when the table changes on disk under the running keeper (tonight's glitch: the heartbeat merge's new sender); a
    keeper that starts on a table it cannot read says so in its heartbeat (and oc.sh engine check judges it), and the
    same turn end it sends is said as waiting, never as a stop."""
    import oc_engine
    import oc_inbox_agent as ia
    from engine.seats import policy
    table = tmp_path / "delivery.toml"
    shipped = policy.TABLE_PATH.read_text(encoding="utf-8")
    table.write_text(shipped, encoding="utf-8")
    monkeypatch.setenv(policy.TABLE_ENV, str(table))
    unknown = ('\n[[row]]\nwhy = "a new sender"\nkinds = ["notice"]\nsenders = ["Engine check, the next one"]\n'
               'class = "at once"\n')                       # a row this code refuses, as 25c090b2's refused 3fae9c9b's
    s, k, rings = a_conductor_on_a_background_task(
        monkeypatch, T0, again=lambda: table.write_text(shipped + unknown, encoding="utf-8"))
    waits = [e for e in s.store.events() if e["kind"] == "seat.waiting"]
    assert rings == [] and [(e["cause"], e["delivery"]) for e in waits] == [("resume", "log only"),
                                                                             ("manager", "log only")]
    assert "background task" in waits[0]["said"] and health.TABLE not in k.heartbeat()["errors"]
    assert ia.load()["items"] == {}                           # nothing reached the inbox: a normal condition
    monkeypatch.setattr(policy, "_LOADED", {})                # a restart: a new process reads the table, now unreadable
    s, k, rings = a_conductor_on_a_background_task(monkeypatch, T0 + 3600)
    (error,) = k.heartbeat()["errors"][health.TABLE]
    assert error.startswith("TableError: ") and "unknown 'Engine check, the next one'" in error
    (ring,) = rings
    assert (ring["kind"], ring["event"], ring["class"]) == ("waiting", "seat.waiting", "batch")
    summary = ia.load()["items"]["1"]["summary"]
    assert summary.startswith(f"{PROG}'s Conductor {COND[:11]} is waiting on its own background work")
    assert "stopped without a next step" not in summary
    beat = health.keeper(s.store)
    verdict = oc_engine.judge(T0 + 3800, {"installed": True, "active": "active", "sub": "running", "restarts": 0,
                                          "since": T0}, {k_: beat.get(k_) for k_ in ("pass", "at", "pid", "errors")},
                              None, {})
    assert verdict["state"] == verdict["kind"] == "table" and "cannot read its delivery table" in verdict["reason"]
    assert "unknown 'Engine check, the next one'" in verdict["reason"]


# ---------------------------------------------------------------------------------------------- RB: a finish never lost

RESULT = "[ap:RES0RB]"
ENDED_DONE = {"owner": "host", "state": "ready", "generation": 3, "last_input_uuid": "u1",
              "native_session_state": "idle", "native_state_required": True}   # a turn ended: nothing in the background


def a_conductor_whose_session_goes(monkeypatch, start: float, *, record: dict, lands: bool, archived_after,
                                     state_dir: Path | None = None):
    """A keeper process on a memory store with a real Switchboard, passing every five seconds as the service does: one
    watched Conductor of a quick program, started on its launch, whose turn ends as the host's ``record`` says (and,
    when it ``lands``, after it wrote its Result: quick_state done naming its Result socket, the socket's heading);
    ``archived_after`` seconds later the host archives its session (None: never). Every ring through the inbox's real
    ring, with the shipped table. → (seats, rings)."""
    import oc_inbox_agent as ia
    from engine.switchboard import watches as W
    from test_engine_watches import CLAUDE, QUICK, card, row
    s, _ = wired()
    inbox_dir = _isolate_inbox_state(monkeypatch, state_dir)
    monkeypatch.setattr(ia, "seats", lambda: s)
    s.hand_over("inbox", to=A, now=start - 3600)
    s.hand_over("primary", to=P, title="Manager-Session-346", ending="adopted", tell=False, now=start - 3600)
    feeds = {**memory_feeds(), "claude": scripted_host(record)}
    root = {"name": f"{PROG} ⚡ QUICK · Demo #prog", "note": QUICK.format(state="working", more=""), "id": "root-demo",
            "registry": [row(1, COND)], "children": []}
    feeds["records"].roots[PROG] = root
    rings: list = []
    k = keeper(s, meta={"feeds": feeds},
               switchboard={"ring": lambda w, r, now: rings.append(r) or ia.ring(
                                w, r, now=now, state_dir=inbox_dir, words=lambda t: (0, "")),
                            "settle": lambda now: {}, "restarts": lambda: [],
                            "stall": lambda target, now: {"stalled": False, "why": "active"}})
    k.run_pass(start - 20)                                    # the process's first pass: its table read, Meta's cursors
    W.register(s.store, key="DEMO01", target=COND, program=PROG, conductor=True, by="oc.sh quick", now=start - 15)
    host = feeds["claude"]
    host.receipts[(COND, "u1")] = {"stamp": CLAUDE["launch"]}
    host.put(card(COND, PROG, start - 10, busy=True, last_input_uuid="u1"))
    feeds["journal"].append({"kind": "edit", "outcome": "accepted", "target": "root-demo", "parent": None})
    k.run_pass(start)                                         # it started on its launch
    if lands:                                                 # its Result: the socket's heading, then quick_state done
        feeds["records"].sockets[RESULT] = {"name": f"{RESULT} Result #prog-result", "note": "\n" * 9 + "## Result\n"}
        root["note"] = QUICK.format(state="done", more=f"  result: '{RESULT}'\n")
        feeds["journal"].append({"kind": "edit", "outcome": "accepted", "target": "root-demo", "parent": None})
    ended = start + 60
    host.put({**host.session(COND), "busy": False})           # its turn ends
    k.run_pass(ended)
    for t in range(5, int(4 * W.HANDOVER_GRACE) + 1, 5):     # a pass every five seconds, through the grace and past it
        if archived_after is not None and t == archived_after:
            record["archived"] = True                         # the host archives the session: Meta reads it gone
            host.put({**host.session(COND), "archived": True})
        k.run_pass(ended + t)
    return s, rings


@pytest.mark.parametrize("record, lands, archived_after, rung, logged", [
    pytest.param(ENDED_DONE, True, 10, ["socket.landed"], [],
                 id="its Result, then its session archived inside the handover grace: the finish rings once"),
    pytest.param(ENDED_DONE, True, 60, ["socket.landed"], ["seat.rested"],
                 id="its Result rang, then its session archived: a rest"),
    pytest.param(IDLE_ON_A_BACKGROUND_TASK, False, None, [], ["seat.waiting"],
                 id="waiting on its background task: logged"),
])
def test_a_finish_rings_once_however_soon_its_session_goes_through_a_real_keeper(monkeypatch, record, lands,
                                                                                archived_after, rung, logged):
    """RB ([ap:AFTRME]; RT's finding 1, [ap:5IBD5M]) through the real path ([ap:RVDI86]): a real keeper pass every five
    seconds, a real Switchboard, the shipped table and a scripted host record. A Conductor that lands its Result and
    whose session the host archives inside the 30 s handover grace has its finish rung, once, as the finish it is
    (socket.landed, batch: nobody waits on it), never journalled as a rest; a finish that already rang leaves the later
    end of its session a rest; a Conductor waiting on its background work stays logged."""
    import oc_inbox_agent as ia
    s, rings = a_conductor_whose_session_goes(monkeypatch, T0, record=dict(record), lands=lands,
                                              archived_after=archived_after)
    verdicts = [e for e in s.store.events() if e["module"] == "sb" and e["kind"].startswith(("seat.", "socket."))]
    assert [r["event"] for r in rings] == rung and [e["kind"] for e in verdicts] == rung + logged
    assert all(e["delivery"] == "log only" for e in verdicts if e["kind"] in logged)
    items = ia.load()["items"]
    assert len(items) == len(rung)                            # one item per ring: the finish never twice, a rest never
    if rung:
        (ring,) = rings
        assert (ring["kind"], ring["class"]) == ("result", "batch")
        assert items["1"]["summary"].startswith(f"{PROG} finished, Result ready: {RESULT}")
    if "seat.rested" in logged:
        assert verdicts[-1]["said"] == "its session is gone after its Result"


# ------------------------------------------------------------------------- a finish rings once ([ap:3TFNU7])

RESULT2 = "[ap:RES0L2]"


def listed(monkeypatch, records) -> None:
    """The records feed's children through the production adapter (WorkflowyRecords.children) over the cache
    listing's own rows (oc_common.cached_children: uuid, name, created, depth), as the live keeper reads a root."""
    import asyncio

    import oc_common
    from engine.meta.feeds import WorkflowyRecords

    async def cached_children(wf, handle):
        return handle, [dict(r) for r in records.roots[handle]["listing"]]
    monkeypatch.setattr(oc_common, "cached_children", cached_children)
    adapter = WorkflowyRecords()
    adapter._run = lambda work: asyncio.run(work(None))
    records.children = adapter.children


def test_a_wake_of_a_finished_conductor_rings_no_old_finish_and_a_new_finish_still_rings_through_a_real_keeper(
        monkeypatch):
    """[ap:3TFNU7] through the real path ([ap:RVDI86]): a real keeper pass, a real Switchboard, the shipped table,
    the inbox's real ring and a scripted host record, replaying Read Aloud [ap:PS9E2E] on 12-01. Its finish rang with
    its Result socket read from the note (landed, its marker, its For the human pointer). Later a write under the
    root made Meta index the program's sockets from the root's listing, titles only (no marker), and a message from
    inside its program woke its Conductor, which recorded it and stopped: that turn end read the socket as not landed
    and rang the same Result again (📥631, B0196.1). Now the same finish is no news (seat.rested, peer, log only),
    and a real new finish, a second leg's Result, still rings once, with its pointer: the listing's node lets the
    leg's landing write re-read its socket."""
    import oc_inbox_agent as ia
    from engine.switchboard import watches as W
    from test_engine_watches import CLAUDE, QUICK, card, row
    s, _ = wired()
    inbox_dir = _isolate_inbox_state(monkeypatch)
    monkeypatch.setattr(ia, "seats", lambda: s)
    s.hand_over("inbox", to=A, now=T0 - 3600)
    s.hand_over("primary", to=P, title="Manager-Session-348", ending="adopted", tell=False, now=T0 - 3600)
    record = dict(ENDED_DONE)
    feeds = {**memory_feeds(), "claude": scripted_host(record)}
    records = feeds["records"]
    root = {"name": f"{PROG} ⚡ QUICK · Demo #prog", "note": QUICK.format(state="working", more=""),
            "id": "root-demo", "registry": [row(1, COND)], "listing": []}
    records.roots[PROG] = root
    listed(monkeypatch, records)
    rings: list = []
    k = keeper(s, meta={"feeds": feeds},
               switchboard={"ring": lambda w, r, now: rings.append(r) or ia.ring(
                                w, r, now=now, state_dir=inbox_dir, words=lambda t: (0, "")),
                            "settle": lambda now: {}, "restarts": lambda: [],
                            "stall": lambda target, now: {"stalled": False, "why": "active"}})
    host = feeds["claude"]

    def write(target, parent=None, kind="edit"):
        feeds["journal"].append({"kind": kind, "outcome": "accepted", "target": target, "parent": parent})

    def lands(socket, node, leg, human, at):
        """A leg's Result: its socket's note gains the heading, then the Conductor's quick_state and 📇 card."""
        records.sockets[socket] = {"name": f"{socket} ⚖️ RESULT · Demo · Leg {leg} · done #prog-result",
                                   "note": "the task\n" + "\n" * 8 + f"## Result\n\nFor the human → {human}\n"}
        write(node, "root-demo")
        root["note"] = QUICK.format(state="done", more=f"  result: '{socket}'\n")
        records.cards[PROG] = {"result": {"state": "done", "at": at, "text": f"Leg {leg} is done."},
                               "owed": {"items": ["Dan: reload the App"]}}
        write("root-demo")

    def turn(uuid, stamp, at):
        """An input wakes the Conductor; it works, then stops (its turn on that input ended cleanly)."""
        host.take_input(COND, uuid, stamp, busy=True)
        k.run_pass(at)
        record["last_input_uuid"] = uuid
        host.put({**host.session(COND), "busy": False})
        k.run_pass(at + 60)
        k.run_pass(at + 60 + W.HANDOVER_GRACE + 1)            # a Conductor's turn end waits out the handover grace

    def verdicts():
        return [(e["kind"], e["cause"], e["delivery"]) for e in s.store.events()
                if e["module"] == "sb" and e["kind"].startswith(("seat.", "socket."))]

    k.run_pass(T0 - 20)                                       # the process's first pass: its table read, Meta's cursors
    W.register(s.store, key="DEMO01", target=COND, program=PROG, conductor=True, by="oc.sh quick", now=T0 - 15)
    host.receipts[(COND, "u1")] = {"stamp": CLAUDE["launch"]}
    host.put(card(COND, PROG, T0 - 10, busy=True, last_input_uuid="u1"))
    write("root-demo")
    k.run_pass(T0)                                            # it started on its launch
    lands(RESULT, "sock1-uuid", 1, "[ap:HUMAN1]", T0 + 50)
    host.put({**host.session(COND), "busy": False})           # its turn ends: the finish
    k.run_pass(T0 + 60)
    k.run_pass(T0 + 60 + W.HANDOVER_GRACE + 1)
    assert [(r["kind"], r["event"]) for r in rings] == [("result", "socket.landed")]
    assert ia.load()["items"]["1"]["summary"].startswith(f"{PROG} finished, Result ready: {RESULT} · For the human "
                                                         f"→ [ap:HUMAN1]")

    # a note filed under the root: Meta reads the root's listing and indexes the sockets it has not seen, titles only
    root["listing"] = [{"uuid": "sock1-uuid", "depth": 1, "created": T0 - 30,
                        "name": records.sockets[RESULT]["name"]},
                       {"uuid": "note-uuid", "depth": 1, "created": T0 + 500, "name": "📝 a peer's landing report"}]
    write("note-uuid", "root-demo", kind="create")
    k.run_pass(T0 + 500)
    turn("u2", CLAUDE["Conductor's steer"], T0 + 600)        # another program's Conductor reports to it (peer)
    assert len(rings) == 1 and verdicts()[-1] == ("seat.rested", "peer", "log only")
    watch = W.find(s.store, PROG)
    assert (watch["facts"]["landed"], watch["facts"]["finish"]["marker"]) == ("Result", "9:## Result")  # reads note, not title "· done"
    assert len(ia.load()["items"]) == 1                       # yet the finish it said is held: nothing reached the inbox

    # a real new finish: Leg 2's socket is filed under the root, its worker lands there, the Conductor names it
    root["listing"].append({"uuid": "sock2-uuid", "depth": 1, "created": T0 + 700,
                            "name": f"{RESULT2} ⚖️ DISPATCHED · Demo · Leg 2 #prog-result"})
    records.sockets[RESULT2] = {"name": root["listing"][-1]["name"], "note": "the task\n"}
    write("sock2-uuid", "root-demo", kind="create")
    host.take_input(COND, "u3", CLAUDE["Manager's Dan rules"], busy=True)   # Dan's go for Leg 2
    k.run_pass(T0 + 700)
    lands(RESULT2, "sock2-uuid", 2, "[ap:HUMAN2]", T0 + 900)
    k.run_pass(T0 + 900)                                      # the landing write re-reads the socket by its node
    record["last_input_uuid"] = "u3"
    host.put({**host.session(COND), "busy": False})
    k.run_pass(T0 + 960)
    k.run_pass(T0 + 960 + W.HANDOVER_GRACE + 1)
    assert [(r["kind"], r["event"], r["class"]) for r in rings] == [("result", "socket.landed", "batch")] * 2
    assert verdicts()[-1] == ("socket.landed", "dan", "batch")
    assert ia.load()["items"]["2"]["summary"].startswith(f"{PROG} finished, Result ready: {RESULT2} · For the human "
                                                         f"→ [ap:HUMAN2]")


# ---------------------------------------------------------------------------------- a turn that ended on an error

OC = "ses_dcf66a5a9ffeQSWKm9kCwfHjJm"   # [ap:FEJ9TL]-004 (Grok 4.7): its turn ended on this error at 10:07:59 UTC
INPUT_TOO_LARGE = {"type": "provider.invalid-request",
                   "message": "gRPC error: Failed to start sampling: [input_too_large] The prompt is too long for this "
                              "model's context window (501974 tokens > 500000 tokens)"}   # as `oc_seat.sh info` read it
PROMPT_TOO_LONG = {"subtype": "success", "is_error": True, "result": "Prompt is too long", "category": "context",
                   "handler": "continuation_needed", "terminal_error": True}
ENDED_ON_U2 = {**ENDED_DONE, "last_input_uuid": "u2"}   # the host's record: the turn on its newest input, u2, ended
ESCALATED = ("1 pending escalation(s) awaiting a disposition (a follow-up is still accepted and records them on its "
             "receipt)")   # the Claude adapter's own line (oc_claude._seat_phase) for an error the host escalated
# The OpenCode error in the card's words (the card's fault detail, part 1's read of the turn's newest error)
OC_ERROR = ("provider.invalid-request: gRPC error: Failed to start sampling: [input_too_large] The prompt is too "
            "long for this model's context window (501974 tokens > 500000 tokens)")


INTERRUPTED = {"subtype": "error_during_execution", "is_error": True, "terminal_reason": "aborted_streaming",
               "result": "", "category": "interrupted", "handler": "record_only",
               "terminal_error": True}   # an authorized interrupt, as the host classified it
ABORTED = {"type": "aborted", "message": "The turn was interrupted."}   # OpenCode's error type is free text: never read


def transcript(start: float, error: dict | None = None, outcome: str | None = None) -> list[dict]:
    """OpenCode's messages as wait_phase reads them at the turn end: the launch, a message from inside the program, the
    turn's newest assistant message (a provider's refusal on it, when ``error``) and the server's idle marker (its
    ``outcome``: failed on an error, else succeeded, unless given)."""
    def message(mid, kind, at, **fields):
        return {"id": mid, "type": kind, "time": {"created": at * 1000}, **fields}
    return [message("m1", "user", start - 10), message("a1", "assistant", start - 5, finish="tool-calls"),
            message("m2", "user", start + 30),
            message("a2", "assistant", start + 31, **({"finish": "error", "error": dict(error)} if error else
                                                      {"finish": "stop"})),
            message("i1", "idle", start + 59, outcome=outcome or ("failed" if error else "succeeded"),
                    **({"error": dict(error)} if error else {}))]


def opencode_card_world(monkeypatch, ends):
    """OpenCode's API faked at its edge (``oc_client``'s reads, which the server's card writer makes): one session in
    /work whose history is ``ends`` (oldest first, as the transcript helper builds it), an empty inbox and no shell."""
    import oc_client
    monkeypatch.setattr(oc_client, "oc_session", lambda sid: {"id": OC, "location": {"directory": "/work"}})
    monkeypatch.setattr(oc_client, "oc_get", lambda path, timeout=None: {})    # the active map: nothing runs
    monkeypatch.setattr(oc_client, "oc_inbox", lambda sid: [])
    monkeypatch.setattr(oc_client, "oc_recent_messages",
                        lambda sid, n=20, **kw: [dict(m) for m in reversed(list(ends))][:n])   # newest first
    monkeypatch.setattr(oc_client, "oc_running_shells", lambda **kw: {})


def a_conductor_after_a_peers_message(monkeypatch, start: float, *, target: str, ends, waited_on: bool = False,
                                      later: int = 0, state_dir: Path | None = None):
    """A keeper process on a memory store with a real Switchboard (each pass: Meta.step, then Switchboard.step): one
    watched Conductor of a quick program, started on its launch, takes a message from inside its program (cause peer,
    as [ap:FEJ9TL]-004's last input was) and ends its turn as ``ends`` scripts it on its card (P3 [ap:Y1I5DT] E2.1):
    OpenCode's transcript through the server's own card writer, ``ServerOpenCode.card``, at its API's edge; Claude's
    ``{record, card}`` — its card at the turn end (``phase``, its ``error``), and ``then``: the card its writer writes
    later. Every ring through the inbox's real ring, with the shipped table; ``waited_on``: the Manager's mark that Dan
    waits on the program stands; ``later``: more passes, each a handover grace after the last. → (seats, rings)."""
    import oc_inbox_agent as ia
    from engine.meta.feeds import MemoryOpenCode, ServerOpenCode
    from engine.seats import policy
    from engine.switchboard import watches as W
    from test_engine_watches import CLAUDE, QUICK, card, row, session, user
    claude = target.startswith("cc-")
    s, _ = wired()
    inbox_dir = _isolate_inbox_state(monkeypatch, state_dir)
    monkeypatch.setattr(ia, "seats", lambda: s)
    s.hand_over("inbox", to=A, now=start - 3600)
    s.hand_over("primary", to=P, title="Manager-Session-348", ending="adopted", tell=False, now=start - 3600)
    if waited_on:
        policy.wait_on(s.store, PROG, by="Manager-Session-348", now=start - 3600)
    feeds = memory_feeds()
    if claude:
        feeds["claude"] = scripted_host(ends["record"])
    else:
        opencode_card_world(monkeypatch, ends)                # idle on the server, no shell of its own running
        monkeypatch.setattr(MemoryOpenCode, "card", lambda self, sid, **kw: ServerOpenCode().card(
            sid, session=None, **{k: v for k, v in kw.items() if k != "session"}))
    feeds["records"].roots[PROG] = {"name": f"{PROG} ⚡ QUICK · Demo #prog", "id": "root-demo",
                                    "note": QUICK.format(state="working", more=""), "registry": [row(1, target)],
                                    "children": []}
    rings: list = []

    def ring(w, r, now):
        rings.append(r)
        return ia.ring(w, r, now=now, state_dir=inbox_dir, words=lambda t: (0, ""))
    k = keeper(s, meta={"feeds": feeds}, switchboard={"ring": ring, "settle": lambda now: {}, "restarts": lambda: [],
                                                      "stall": lambda target, now: {"stalled": False, "why": "active"}})
    k.run_pass(start - 20)                                    # the process's first pass: its table read, Meta's cursors
    W.register(s.store, key="DEMO01", target=target, program=PROG, conductor=True, by="oc.sh quick", now=start - 15)
    host, server = feeds["claude"], feeds["opencode"]
    if claude:
        host.receipts[(target, "u1")] = {"stamp": CLAUDE["launch"]}
        host.put(card(target, PROG, start - 10, busy=True, last_input_uuid="u1"))
    else:
        server.messages[target] = [user("m1", start - 10, CLAUDE["launch"])]
        server.write(session(target, PROG, start - 10, start - 10))
        server.busy.add(target)
    feeds["journal"].append({"kind": "edit", "outcome": "accepted", "target": "root-demo", "parent": None})
    k.run_pass(start)                                         # it started on its launch
    if claude:
        host.take_input(target, "u2", CLAUDE["worker's report"], busy=True)
    else:
        server.messages[target].append(user("m2", start + 30, CLAUDE["worker's report"]))
        server.write(session(target, PROG, start - 10, start + 30))
    k.run_pass(start + 30)                                    # a message from inside its program, while it works
    if claude:
        if ends.get("card"):
            host.records[target] = dict(ends["card"])         # the card its writer writes at the turn end
        host.put({**host.session(target), "busy": False})
    else:
        server.busy.discard(target)
        server.write(session(target, PROG, start - 10, start + 60))
    k.run_pass(start + 60)                                    # its turn ends
    k.run_pass(start + 60 + W.HANDOVER_GRACE + 1)             # a Conductor's turn end waits out the handover grace
    for n in range(2, later + 2):
        if claude and ends.get("then"):                       # its writer's next card: how the turn ended, read now
            host.records[target] = dict(ends["then"])
            host.put({**host.session(target), "busy": False})
        k.run_pass(start + 60 + n * (W.HANDOVER_GRACE + 1))
    return s, rings


def told(s) -> tuple[list, list]:
    """Meta's turn ends (phase, reasons) and the watches' verdicts (kind, cause, delivery) in the journal."""
    events = s.store.events()
    return ([(e["phase"], e["reasons"]) for e in events if e["kind"] == "seat.ended"],
            [(e["kind"], e["cause"], e["delivery"]) for e in events
             if e["module"] == "sb" and e["kind"].startswith(("seat.", "socket."))])


@pytest.mark.parametrize("target, ends, reasons", [
    pytest.param(OC, transcript(T0, INPUT_TOO_LARGE),
                 ["the last episode failed", f"terminal_error: {OC_ERROR}"],
                 id="opencode: the live event, a provider's refusal (input_too_large)"),
    pytest.param(COND, {"record": ENDED_ON_U2, "card": {"phase": "failed", "error": "Prompt is too long"}},
                 ["the last episode failed", "terminal_error: Prompt is too long"],
                 id="claude: its newest input's result is_error, Prompt is too long"),
    pytest.param(COND, {"record": ENDED_ON_U2, "card": {"phase": "failed", "error": "Prompt is too long"}},
                 ["the last episode failed", "terminal_error: Prompt is too long"],
                 id="claude: a background-task wake-up's turn (on no receipt): its writer's card is the same"),
    pytest.param(COND, {"record": ENDED_ON_U2, "card": {"phase": "failed", "error": "Prompt is too long"}},
                 ["the last episode failed", "terminal_error: Prompt is too long"],
                 id="claude: the host escalated it: its card is the same (the escalation line is the host's own)"),
])
def test_a_turn_that_ended_on_an_error_is_failed_and_rings_through_a_real_keeper(monkeypatch, target, ends, reasons):
    """[ap:SWMJNK] through the real path ([ap:RVDI86]): a Conductor took a message from inside its program (cause
    peer) and its turn ended on an error, so every later input fails the same way: a stop without a next step. P3
    [ap:Y1I5DT] E2.1: Meta reads the session's card — the error is the card's failed episode and its fault (part 1's
    read), never a receipt Meta reads itself — so the turn end is failed, never done; the watch rings it as needing
    attention (seat.failed; the batch, for a program nobody waits on), never seat.rested. The live event ([ap:FEJ9TL]-004,
    10:07:59 UTC) replayed: it was done, then rested, log only, and nothing rang for 45 minutes. A Claude case whose
    receipt carried the error, whose wake-up read no receipt, and whose host escalated it now reach Meta as the same
    card: how the host got there is its writer's, and Meta tells all three alike."""
    import oc_inbox_agent as ia
    s, rings = a_conductor_after_a_peers_message(monkeypatch, T0, target=target, ends=ends)
    ended, verdicts = told(s)
    assert ended == [("failed", reasons)] and verdicts == [("seat.failed", "peer", "batch")]
    (ring,) = rings
    assert (ring["kind"], ring["event"], ring["class"], ring["cause"]) == ("failed", "seat.failed", "batch", "peer")
    item = ia.load()["items"]["1"]
    short = target[:11] if target.startswith("cc-") else target
    assert item["summary"].startswith(f"{PROG}'s Conductor {short} needs attention: {reasons[0][:120]}")
    assert all(f"- attention: {reason}" in item["text"] for reason in reasons)


@pytest.mark.parametrize("target, ends", [
    pytest.param(OC, transcript(T0), id="opencode: a clean turn"),
    pytest.param(COND, {"record": ENDED_ON_U2}, id="claude: a clean turn"),
    pytest.param(COND, {"record": ENDED_ON_U2},
                 id="claude: the host has no receipt (the card cannot tell: the record's own done)"),
])
def test_a_clean_turn_after_a_peers_message_rests(monkeypatch, target, ends):
    """RT unchanged ([ap:5IBD5M]): a turn that ended cleanly after a message from inside its program rests, logged and
    never rung; P3 [ap:Y1I5DT] E2.1: the card says done — a newest input with no receipt leaves the episode's outcome
    unknown on the card, which still reads done, never attention."""
    import oc_inbox_agent as ia
    s, rings = a_conductor_after_a_peers_message(monkeypatch, T0, target=target, ends=ends)
    ended, verdicts = told(s)
    assert ended == [("done", [])] and verdicts == [("seat.rested", "peer", "log only")]
    assert rings == [] and ia.load()["items"] == {}


def test_an_unread_receipt_decides_nothing_until_it_reads(monkeypatch):
    """UNKNOWN decides nothing, never attention from doubt, and never a clean end either (R10 [ap:AFOLBN]; the
    Conductor's reading, [ap:NQMFIO]), re-expressed on card/1 (P3 [ap:Y1I5DT] E2.1): the host's writer reads the
    newest input's receipt; while it cannot, its card reads unknown, so Meta records no turn end and reads it again
    each pass, as `oc.sh wait` reads it UNKNOWN; once the writer's next card says how the turn ended, it rests."""
    import oc_inbox_agent as ia
    s, rings = a_conductor_after_a_peers_message(monkeypatch, T0, target=COND, later=0, ends={
        "record": ENDED_ON_U2, "card": {"phase": "unknown"}, "then": {"phase": "done"}})
    assert told(s) == ([], []) and rings == []                              # unread at the turn end and the pass after
    s, rings = a_conductor_after_a_peers_message(monkeypatch, T0, target=COND, later=2, ends={
        "record": ENDED_ON_U2, "card": {"phase": "unknown"}, "then": {"phase": "done"}})
    ended, verdicts = told(s)
    assert ended == [("done", [])] and verdicts == [("seat.rested", "peer", "log only")]
    assert rings == [] and ia.load()["items"] == {}


@pytest.mark.parametrize("target, ends, waited_on, phase, verdict", [
    pytest.param(OC, transcript(T0, INPUT_TOO_LARGE), True, "failed", ("seat.failed", "peer", "at once"),
                 id="opencode: the live error, Dan waits on its program: at once"),
    pytest.param(COND, {"record": ENDED_ON_U2, "card": {"phase": "failed", "error": "Prompt is too long"}}, True,
                 "failed", ("seat.failed", "peer", "at once"), id="claude: Prompt is too long, waited on: at once"),
    pytest.param(COND, {"record": ENDED_ON_U2, "card": {"phase": "attention"}}, True, "attention",
                 ("seat.stalled", "peer", "batch"), id="claude: an authorized interrupt, waited on: the batch"),
    pytest.param(OC, transcript(T0, ABORTED, outcome="interrupted"), True, "attention",
                 ("seat.stalled", "peer", "batch"), id="opencode: a turn OpenCode says was interrupted: the batch"),
    pytest.param(OC, transcript(T0, INPUT_TOO_LARGE), False, "failed", ("seat.failed", "peer", "batch"),
                 id="opencode: the live error of a program nobody waits on: the batch"),
])
def test_an_error_stop_of_a_program_dan_waits_on_rings_at_once_and_an_interrupt_does_not(
        monkeypatch, target, ends, waited_on, phase, verdict):
    """[ap:Q6S2S2], Dan: "That error should ring at once." Through the real classify path (the keeper's watches,
    policy.classify over the shipped table, the inbox's real ring): a turn that ended on an error its backend recorded
    (seat.failed) of a program Dan waits on goes to the primary at once, as its death would; a deliberate interrupt
    (the host's own category, OpenCode's own idle outcome) stays attention in the batch, as does the error stop of a
    program he does not wait on. Only a finish ends his wait: the mark stays."""
    from engine.seats import policy
    s, rings = a_conductor_after_a_peers_message(monkeypatch, T0, target=target, ends=ends, waited_on=waited_on)
    ended, verdicts = told(s)
    assert [p for p, _ in ended] == [phase] and verdicts == [verdict]
    (ring,) = rings
    assert (ring["kind"], ring["event"], ring["class"]) == (phase, verdict[0], verdict[2])
    assert policy.waited_on(s.store, PROG) is waited_on


def test_keeper_real_ring_and_batch_log_writes_resolve_to_private_state_dir(tmp_path, monkeypatch):
    """Attributable isolation proof (Desk-420 DR-005 item 2 / wall-clock pass 18): the real oc_inbox_agent.log_event
    writer invoked via oc_inbox_agent.ring and engine.seats.batch._log lands its [ap:DEMO01] JSONL records in a private
    destination both under conftest and when a helper runs without conftest isolation."""
    import oc_inbox_agent as ia

    # 1. Explicit private destination: both ring (in/urgent) and batch._log (composed/batched) land in private log.jsonl.
    private_dir = tmp_path / "private-inbox"
    a_conductor_after_a_peers_message(monkeypatch, T0, target=OC, ends=transcript(T0, INPUT_TOO_LARGE),
                                      waited_on=True, state_dir=private_dir)
    assert ia._dir(None) == private_dir
    rows = [json.loads(line) for line in (private_dir / "log.jsonl").read_text(encoding="utf-8").splitlines()]
    events = [r["event"] for r in rows]
    assert "in" in events and "urgent" in events
    assert any(r.get("program") == PROG and r.get("at") == T0 + 91.0 for r in rows)

    # 2. Simulated no-conftest call (ia.STATE_DIR pointing at the live default): helper still redirects off live state.
    monkeypatch.setattr(ia, "STATE_DIR", _LIVE_INBOX_STATE_DIR)
    a_conductor_after_a_peers_message(monkeypatch, T0, target=OC, ends=transcript(T0, INPUT_TOO_LARGE))
    resolved = Path(ia._dir(None)).resolve()
    assert resolved != _LIVE_INBOX_STATE_DIR
    fallback_rows = [json.loads(line) for line in (resolved / "log.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [r["event"] for r in fallback_rows] == ["in", "held"]
    assert fallback_rows[0]["program"] == PROG and fallback_rows[0]["at"] == T0 + 91.0


def test_a_store_on_disk_shares_the_heartbeat_with_a_cli_reader(tmp_path):
    store = Store.open(tmp_path / FILE_NAME)
    backend = FakeBackend()
    from engine.seats import Seats
    s = Seats(store, door=Door(store, {"claude": backend, "opencode": backend}))
    keeper(s).run_pass(T0)
    reader = Store.open(tmp_path / FILE_NAME)
    assert health.keeper(reader)["pass"] == 1


def test_w1_g_keeper_injects_close_actuators_and_runs_after_holds_before_switchboard(monkeypatch):
    from engine.meta import Meta
    from engine.meta.closes import Close
    from engine.switchboard import Switchboard
    s, backend = wired()
    order, injected = [], []
    monkeypatch.setattr(Meta, "admit_holds", lambda self, now: order.append("holds"))
    def close_step(self, **kwargs):
        order.append("closes")
        injected.append((self.door, self.read_holds, kwargs["now"]))
        return {"admitted": 2, "errors": []}
    monkeypatch.setattr(Close, "step", close_step)
    monkeypatch.setattr(Switchboard, "step", lambda *a, **kw: order.append("switchboard") or {"did": [], "errors": []})
    k = keeper(s)
    report = k.run_pass(T0)
    assert order[:3] == ["holds", "closes", "switchboard"]
    assert injected[0][0] is s.door and callable(injected[0][1]) and injected[0][2] == T0
    assert report["steps"]["closes"] == ["admitted 2"]
