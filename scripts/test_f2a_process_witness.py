"""F2-A local proofs (no native service, no live App): the six migrated /proc consumers read one shared witness,
new records carry the boot id that keeps a start tick comparable across reboots, and the return lane names typed
diagnostics rather than an unqualified ``stalled``."""
from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

import pytest

import oc_doorbell
import oc_export_git
import oc_inbox_agent
import oc_view_cache
import oc_view_run
from proc_witness import boot_id, proc_witness


def _zombie():
    """A child the kernel holds as a zombie while it is unreaped, or a skip where this system cannot hold one."""
    child = subprocess.Popen(["true"])
    deadline = time.time() + 5
    while time.time() < deadline:
        try:
            text = Path(f"/proc/{child.pid}/stat").read_text()
        except OSError:
            break
        if text[text.rfind(")") + 2:].split()[0] == "Z":
            return child
        time.sleep(0.02)
    os.waitpid(child.pid, 0)
    pytest.skip("this system could not hold a child as a zombie")


def test_proc_start_is_the_shared_witness_and_a_zombie_reads_gone():
    live = proc_witness(os.getpid())
    assert live is not None and boot_id() is not None
    assert oc_doorbell.proc_start(os.getpid()) == str(live["start_ticks"])
    zombie = _zombie()
    try:
        assert oc_doorbell.proc_start(zombie.pid) is None     # exited but unreaped: not a live waiter
    finally:
        os.waitpid(zombie.pid, 0)


def test_doorbell_alive_requires_the_recorded_boot():
    entry = {"pid": os.getpid(), "pid_start": oc_doorbell.proc_start(os.getpid())}
    assert oc_doorbell.alive(entry) is True                    # a legacy record: the start tick on this boot
    assert oc_doorbell.alive({**entry, "boot_id": boot_id()}) is True
    assert oc_doorbell.alive({**entry, "boot_id": "another boot"}) is False
    assert oc_doorbell.alive({**entry, "pid_start": "0"}) is False


def test_view_cache_process_matches_reads_the_recorded_boot_and_keeps_legacy_records():
    start = oc_view_run.process_start(os.getpid())
    assert oc_view_cache._process_matches(os.getpid(), start) is True
    assert oc_view_cache._process_matches(os.getpid(), start, boot_id()) is True
    assert oc_view_cache._process_matches(os.getpid(), start, "another boot") is False
    assert oc_view_cache._process_matches(os.getpid(), "0") is False


def test_view_run_owner_alive_reads_the_owner_boot_id():
    run = {"ownerPid": os.getpid(), "ownerStart": oc_view_run.process_start(os.getpid())}
    assert oc_view_run.owner_alive(run) is True
    assert oc_view_run.owner_alive({**run, "ownerBootId": boot_id()}) is True
    assert oc_view_run.owner_alive({**run, "ownerBootId": "another boot"}) is False


def test_export_proc_alive_and_new_wait_marks_carry_the_boot(tmp_path):
    start = oc_export_git.proc_start_time(os.getpid())
    assert oc_export_git.proc_alive(os.getpid(), start) is True
    assert oc_export_git.proc_alive(os.getpid(), start, boot_id()) is True
    assert oc_export_git.proc_alive(os.getpid(), start, "another boot") is False
    waiting = tmp_path / ".git" / "nexus-export" / "waiting"
    mark = oc_export_git._acquire_wait_mark(waiting)
    try:
        assert "~" + boot_id() in mark.name                    # the new record names its boot
        repo = oc_export_git.Repo(tmp_path)
        assert repo.has_live_waiters() is True
    finally:
        oc_export_git._release_wait_mark(mark)
    assert oc_export_git.Repo(tmp_path).has_live_waiters() is False
    legacy = waiting / f"{os.getpid()}-{start}"
    legacy.write_text(f"{os.getpid()} {start}\n", encoding="ascii")
    try:
        assert oc_export_git.Repo(tmp_path).has_live_waiters() is True   # a legacy mark still reads on this boot
    finally:
        legacy.unlink()


def test_inbox_process_alive_reads_the_stored_witness_and_its_boot():
    live = proc_witness(os.getpid())
    assert oc_inbox_agent._process_alive({"pid": os.getpid(), "witness": live}) is True
    assert oc_inbox_agent._process_alive(
        {"pid": os.getpid(), "witness": {**live, "boot_id": "another boot"}}) is False
    assert oc_inbox_agent._process_alive({"pid": os.getpid()}) is True        # no stored witness: exists
    gone = subprocess.Popen(["true"])
    os.waitpid(gone.pid, 0)
    assert oc_inbox_agent._process_alive({"pid": gone.pid, "witness": None}) is False


def test_return_lane_names_typed_diagnostics_and_never_an_unqualified_stalled(monkeypatch):
    import session_card
    import seat_turn
    from engine.switchboard import return_lanes
    from test_turn_end_on_card import phase_card
    from test_seat_turn_card import CC
    advisory = phase_card("done", "claude", CC)
    advisory["work"]["advisories"] = ["background_level_unknown"]
    codes = session_card.assess(advisory)["diagnostics"]["codes"]
    assert "collection_blocked:advisory" in codes and "stalled" not in codes
    stalled = phase_card("done", "claude", CC)
    stalled["writer"] = {"tick_age_ms": 40000, "stalled": True}
    codes = session_card.assess(stalled)["diagnostics"]["codes"]
    assert "writer_stalled" in codes and "stalled" not in codes
    turn = seat_turn._card_turn(stalled)
    assert turn.phase == "unknown" and "stalled" not in turn.phase
    monkeypatch.setattr(return_lanes, "TURN_END", lambda session: turn)
    monkeypatch.setattr(return_lanes, "NOTE_READER", lambda handle: "")
    snapshot = return_lanes._snapshot(None, {"target": "ses_f2a_stall"}, now=0.0)
    assert snapshot["native"]["phase"] == "unknown" and "stalled" not in snapshot["native"]["phase"]
    assert return_lanes._unclean_end(snapshot) is None


def test_socket_occupied_reads_published_cards_strictly_and_flat_records_through_the_writer():
    """Conductor -042's two input forms: a published card/body path goes through session_card.from_neon_body with
    every currency check (a stale, pending, malformed or missing-card1 input is occupied, never rebuilt from flat
    facts); a flat stored execution record is converted once by the host's pure writer. Both end in the one
    session_card.socket_occupied predicate."""
    import oc_agy
    from claude_headless.card_writer import neon_card
    from test_agy_feed import execution
    record = execution(last_input_uuid="in-1", turned_generation=1,
                       schedule_scan={"requests": {}, "prefix_through": -1, "live_from": 0}, schedule_denied=[])
    assert oc_agy.socket_occupied(record) is False                        # flat form: idle with complete facts
    assert oc_agy.socket_occupied(execution(own_turn="running", fully_idle=False,
                                            last_input_uuid="in-1")) is True
    card = neon_card(record, source={})
    body = {"id": card["id"], "card1": card, "version": 3, "card_version": 3, "agy_version": 3}
    assert oc_agy.socket_occupied(body) is False                          # published body (card1), current
    answer = {"card": body, "version": 3, "card_version": 3, "store": {"identity": "fixture"}}
    assert oc_agy.socket_occupied(answer) is False                        # card answer envelope, current
    # Strict currency: stale, pending, malformed or missing-card1 published inputs are unknown -> occupied, and none
    # of them is rebuilt from the record's flat facts.
    assert oc_agy.socket_occupied({**body, "version": 4, "card_version": 3}) is True
    assert oc_agy.socket_occupied({**answer, "card_version": 2}) is True
    assert oc_agy.socket_occupied({**answer, "card": None, "card_pending": True}) is True
    assert oc_agy.socket_occupied({**body, "card1": None}) is True
    assert oc_agy.socket_occupied({**body, "card1": {"format": "not-card/1"}}) is True
    # The card answer's own read-path writer age is a currency check too: a stalled answer is occupied.
    assert oc_agy.socket_occupied({**answer, "writer": {"tick_age_ms": 40000, "stalled": True}}) is True
    assert oc_agy.socket_occupied({**record, "card_pending": True}) is True
    assert oc_agy.socket_occupied({**record, "card": None, "card_pending": False}) is True
    assert oc_agy.socket_occupied({**record, "id": record["execution_id"],
                                  "card_version": 3, "execution_id": None}) is True
    assert oc_agy.socket_occupied({**record, "card_version": 3}) is False
