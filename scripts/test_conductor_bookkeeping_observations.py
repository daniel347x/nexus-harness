"""P3's append-only consumer projection never authorizes or gates native work."""
import asyncio
import json
import os
from pathlib import Path
import sqlite3

import pytest

import conductor_bookkeeping as B
from engine.relay.store import RelayNotMigrated, RelayStore
from engine.room import Room
from engine.store import Store
import usage_db_phases
from test_conductor_bookkeeping_forms import run_block
from test_oc_step import StepRuntime, episode, execute, full_job, install, start_for
from test_oc_handoff import (
    _legacy_room_seam,
    test_handoff_carries_without_recounting,
    test_handoff_state_and_open_prefix_size_tracking,
)


def test_stable_episode_updates_and_completion_clocks(tmp_path):
    path = str(tmp_path / "returns.jsonl")
    one = episode("ses_worker")
    B.observe_return(one, observation_file=path)
    update = B.observe_return({**one, "returned_at": "2026-12-01T06:55:00Z", "handled_at": "2026-12-01T07:00:00Z"},
                              observation_file=path)
    assert update["returned_at"] == one["returned_at"]
    B.observe_return(episode("ses_worker", "call-2"), observation_file=path)
    B.observe_return(episode("[ap:SERIES]", "stop-2", kind="relay"), observation_file=path)
    rows = [json.loads(line) for line in Path(path).read_text().splitlines()]
    assert len({r["return_id"] for r in rows}) == 3
    assert all(row["kind"] in ("seat", "relay", "in_series_piece_check") for row in rows)
    for kind in ("timer", "running", "unknown", "self-resume"):
        with pytest.raises(B.BookkeepingError):
            B.observe_return({**one, "kind": kind}, observation_file=path)


def test_handlers_and_paid_call_join_are_factual(tmp_path):
    path = str(tmp_path / "returns.jsonl")
    one = episode()
    joined = {**one, "input_id": "native-input-1", "base_call_ids": ["ledger-call-1"],
              "handler": "fork", "fork_session": "cc-fork", "fork_call_ids": ["ledger-fork-1"]}
    B.observe_return(joined, observation_file=path)
    kept = B.observe_return(one, observation_file=path)
    assert kept["input_id"] == "native-input-1" and kept["fork_call_ids"] == ["ledger-fork-1"]
    script = {k: v for k, v in episode("ses_script").items() if k != "base_session"}
    script["handler"] = "script"
    assert "base_session" not in B.observe_return(script, observation_file=path)
    runtime = StepRuntime(tmp_path / "operation")
    install(runtime, run_block(next=full_job(), start=start_for()))
    result = execute(runtime)
    rows = [json.loads(line) for line in Path(result["observations"]["path"]).read_text().splitlines()]
    incoming = [r for r in rows if r["return_id"] == one["return_id"]][-1]
    assert incoming["handled_at"] and "input_id" not in incoming and "base_call_ids" not in incoming
    assert runtime.events.index("card") < runtime.events.index("wait cc-created-1")


def test_projection_failure_does_not_gate_execution(tmp_path, monkeypatch):
    runtime = StepRuntime(tmp_path)
    install(runtime, run_block(next=full_job(), start=start_for()))
    original = B.observe_return
    monkeypatch.setattr(B, "observe_return", lambda *a, **k: (_ for _ in ()).throw(OSError("A controlled disk failure.")))
    first = execute(runtime)
    assert len(runtime.started) == len(runtime.waited) == 1 and first["outcome"] == "completed"
    assert first["observations"]["pending"] and first["observations"]["limitations"]
    journal = Path(first["journal"])
    before = journal.read_bytes()
    monkeypatch.setattr(B, "observe_return", original)
    result = execute(runtime)
    # Locked S8 replays the final journal, including its honest pending
    # coverage, without constructing an executor or retrying publications.
    assert result == first and len(runtime.started) == 1 and journal.read_bytes() == before
    known, _limitations = B._known_handoff_observations(journal.parent.parent)
    assert len(known) == 2 and result["observations"]["pending"]
    assert json.loads(before)["observation_records"] == result["observation_records"]


@pytest.mark.parametrize("quick", [False, True])
def test_state_and_open_prefix_size_tracking(tmp_path, quick):
    runtime = StepRuntime(tmp_path, quick=quick)
    run = run_block(next={"mode": "none"}, start=None)
    run["state"]["set"]["next_step"] = "A café observation 🧭. " * 2500
    install(runtime, run)
    result = execute(runtime)
    state_handle = "[ap:PROG]" if quick else "[ap:STATE]"
    note = runtime.notes[state_handle][1]
    if quick:
        body, offset, key, value = B._document(note, "quick_state")
        measured = note[offset + body.rfind("\n", 0, key.start_mark.index) + 1:offset + value.end_mark.index]
    else:
        measured = note
    assert result["state_bytes_after"] == len(measured.encode("utf-8")) > 40000
    rows = [json.loads(line) for line in Path(result["observations"]["path"]).read_text().splitlines()]
    handled = [r for r in rows if r.get("handled_at")][-1]
    assert all(handled[k] == result[k] for k in
               ("state_handle", "state_bytes_after", "state_bytes_basis", "state_bytes_measured_at"))
    assert not runtime.started and not runtime.waited


def test_interrupted_final_line_is_repaired_from_the_durable_pending_record(tmp_path):
    runtime = StepRuntime(tmp_path)
    install(runtime, run_block(next={"mode": "none"}, start=None))
    result = execute(runtime)
    path = Path(result["observations"]["path"])
    lines = path.read_bytes().splitlines(keepends=True)
    torn = b"".join(lines[:-1]) + lines[-1][:15]
    path.write_bytes(torn)
    repeated = execute(runtime)
    assert repeated == result and path.read_bytes() == torn
    known, limitations = B._known_handoff_observations(path.parent)
    assert episode()["return_id"] in known and any("incomplete" in item for item in limitations)
    # The existing append owner, not a completed repeat or another repair
    # engine, still repairs that exact tail from its durable episode.
    B.observe_return(known[episode()["return_id"]], observation_file=str(path))
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    assert {r["return_id"] for r in rows} == {episode()["return_id"]}


def test_native_episode_adapters_use_owner_clocks_and_ignore_copied_calls(monkeypatch):
    import oc_client
    import oc_claude
    import seat_turn
    born = 1800000000000
    messages = [{"id": "msg_own", "type": "assistant", "time": {"created": born + 10, "completed": born + 20}},
                {"id": "msg_idle", "type": "idle", "time": {"created": born + 30}}]
    monkeypatch.setattr(seat_turn, "turn_end", lambda target: seat_turn.TurnEnd(
        phase="done", reasons=("The newest turn is complete.",), evidence={"messages": messages}))
    monkeypatch.setattr(oc_client, "oc_get", lambda *args, **kwargs: {"time": {"created": born}})
    first = B.seat_return_evidence("ses_worker", program="[ap:PROG]")
    assert first["returned_at"] == B._utc(born + 30, milliseconds=True)
    assert first == B.seat_return_evidence("ses_worker", program="[ap:PROG]")
    messages[-1]["id"] = "msg_next_idle"
    assert first["return_id"] != B.seat_return_evidence("ses_worker", program="[ap:PROG]")["return_id"]
    messages[0]["time"]["created"] = born - 10
    assert B.seat_return_evidence("ses_worker", program="[ap:PROG]") is None
    record = {"last_input_uuid": "native-input-1", "last_activity_at": 1800000030}
    result = {"cursor": "store:13"}
    monkeypatch.setattr(oc_claude, "status", lambda target: {"phase": "done", "record": record, "last_result": result})
    first = B.seat_return_evidence("cc-worker", program="[ap:PROG]")
    assert first["returned_at"] == B._utc(1800000030) and first["completion_input_id"] == "native-input-1"
    record["last_input_uuid"], result["cursor"] = "native-input-2", "store:24"
    assert first["return_id"] != B.seat_return_evidence("cc-worker", program="[ap:PROG]")["return_id"]
    monkeypatch.setattr(oc_claude, "status", lambda target: {"phase": "unknown", "record": record, "last_result": result})
    assert B.seat_return_evidence("cc-worker", program="[ap:PROG]") is None


@pytest.fixture
def relay_db(tmp_path, monkeypatch):
    """A migrated SQLite relay, with no legacy relay state in either isolated home."""
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path / "empty_home"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "empty_state"))
    path = tmp_path / "engine.sqlite3"
    with Store.open(path) as store:
        relays = RelayStore(store)
        with store.write("relay") as tx:
            tx.execute("INSERT INTO relay_meta(key, value) VALUES ('migrated_at', ?)", ("1796108400",))
        relays.create_series(
            "[ap:SERIES]", program_ap="[ap:PROG]", standing_prompt_ap="[ap:PROMPT]",
            standing_prompt_sha256="c" * 64, worktree_path=str(tmp_path / "wt"),
            branch="test/relay-evidence", base_sha="1" * 40, head_sha="1" * 40,
            started_at=1796108300,
        )
    return path


def test_relay_episode_adapter_uses_terminal_owner_generation(relay_db):
    with Store.open(relay_db) as store:
        RelayStore(store).finish_series(
            "[ap:SERIES]", outcome_code=3, outcome_reason="check_due", finished_at=1796108400)
    first = B.relay_return_evidence("[ap:SERIES]", program="[ap:PROG]")
    assert first["kind"] == "relay" and first["returned_at"] == "2026-12-01T07:00:00Z"
    with Store.reader(relay_db) as store:
        state = Room(store).relay_status("[ap:SERIES]")["data"]
    assert first["return_id"] == B._digest(["[ap:PROG]", "[ap:SERIES]", state["ended"], state["outcome"]])
    assert first == B.relay_return_evidence("[ap:SERIES]", program="[ap:PROG]")
    with Store.open(relay_db) as store:
        RelayStore(store).finish_series(
            "[ap:SERIES]", outcome_code=3, outcome_reason="check_due", finished_at=1796108460)
    assert first["return_id"] != B.relay_return_evidence("[ap:SERIES]", program="[ap:PROG]")["return_id"]
    with Store.open(relay_db) as store:
        RelayStore(store).resume_series("[ap:SERIES]")
    assert B.relay_return_evidence("[ap:SERIES]", program="[ap:PROG]") is None
    assert B.relay_return_evidence("[ap:ABSENT]", program="[ap:PROG]") is None


def test_interim_relay_clock_requires_the_actual_wait_and_piece_kind_is_explicit(relay_db, tmp_path):
    with Store.open(relay_db) as store:
        RelayStore(store).set_interim_return("[ap:SERIES]", report_ap="[ap:REPORT]", consumed=False)
    assert B.relay_return_evidence(
        "[ap:SERIES]", program="[ap:PROG]", observed_at="2026-12-01T07:05:00Z") is None
    with Store.open(relay_db) as store:
        RelayStore(store).consume_interim_return("[ap:SERIES]")
    assert B.relay_return_evidence("[ap:SERIES]", program="[ap:PROG]") is None
    first = B.relay_return_evidence("[ap:SERIES]", program="[ap:PROG]", observed_at="2026-12-01T07:05:00Z")
    later = B.relay_return_evidence("[ap:SERIES]", program="[ap:PROG]", observed_at="2026-12-01T07:06:00Z")
    assert first["return_id"] == later["return_id"]
    assert first["return_id"] == B._digest(["[ap:PROG]", "[ap:SERIES]", "[ap:REPORT]", "interim"])
    assert first["returned_at"] == "2026-12-01T07:05:00Z"
    assert later["returned_at"] == "2026-12-01T07:06:00Z"
    path = str(tmp_path / "returns.jsonl")
    B.observe_return(first, observation_file=path)
    assert B.observe_return(later, observation_file=path)["returned_at"] == first["returned_at"]
    author = {**episode("cc-series-author"), "title": "A series author"}
    assert B.observe_return(author, observation_file=path)["kind"] == "seat"
    check = {**episode("cc-piece-check"), "kind": "in_series_piece_check", "series": "[ap:SERIES]"}
    assert B.observe_return(check, observation_file=path)["kind"] == "in_series_piece_check"


def test_relay_reconcile_start_uses_room_owner_or_terminal_evidence(relay_db):
    import proc_witness
    compiled, job = {"owner": "relay", "verb": "start"}, {"key": "main", "kind": "relay"}
    with Store.reader(relay_db) as store:
        room = Room(store)
        runtime = B.BookkeepingRuntime(room=room)

        def reconcile(target="[ap:SERIES]"):
            return asyncio.run(runtime.reconcile_start(compiled, journal={}, job=job, receipt={"target": target}))

        assert reconcile()["status"] == "unknown"
        assert reconcile("[ap:ABSENT]")["status"] == "unknown"
        witness = proc_witness.proc_witness(os.getpid())
        assert witness is not None
        with Store.open(relay_db) as writer:
            RelayStore(writer).resume_series(
                "[ap:SERIES]", owner_pid=witness["pid"], owner_start=str(witness["start_ticks"]),
                owner_boot_id=witness["boot_id"])
        assert reconcile()["status"] == "running"
        with Store.open(relay_db) as writer:
            RelayStore(writer).resume_series(
                "[ap:SERIES]", owner_pid=99999999, owner_start="0", owner_boot_id="dead-boot")
        assert reconcile()["status"] == "unknown"
        with Store.open(relay_db) as writer:
            RelayStore(writer).finish_series(
                "[ap:SERIES]", outcome_code=0, outcome_reason="completed", finished_at=1796108400)
        completed = reconcile()
        assert completed["status"] == "running" and completed["evidence"]["owner_alive"] is False
        assert store.read("SELECT 1")[0][0] == 1  # The supplied Room is borrowed, not closed.


def test_relay_readers_propagate_migration_pending_and_close_owned_readers(relay_db, monkeypatch):
    with Store.open(relay_db) as store:
        with store.write("relay") as tx:
            tx.execute("DELETE FROM relay_meta WHERE key = 'migrated_at'")
    opened = []
    reader = Store.reader

    def traced_reader(*args, **kwargs):
        store = reader(*args, **kwargs)
        opened.append(store)
        return store

    monkeypatch.setattr(Store, "reader", traced_reader)
    with pytest.raises(RelayNotMigrated):
        B.relay_return_evidence("[ap:SERIES]", program="[ap:PROG]")
    with pytest.raises(RelayNotMigrated):
        asyncio.run(B.BookkeepingRuntime().reconcile_start(
            {"owner": "relay", "verb": "start"}, journal={}, job={},
            receipt={"target": "[ap:SERIES]"}))
    assert len(opened) == 2 and all(store.read_only for store in opened)
    for store in opened:
        with pytest.raises(sqlite3.ProgrammingError, match="closed"):
            store.read("SELECT 1")


def test_relay_evidence_borrows_room_and_closes_owned_reader_on_success(relay_db, monkeypatch):
    with Store.open(relay_db) as store:
        RelayStore(store).finish_series(
            "[ap:SERIES]", outcome_code=0, outcome_reason="completed", finished_at=1796108400)
    owned = Store.reader(relay_db)
    monkeypatch.setattr(Store, "reader", lambda: owned)
    first = B.relay_return_evidence("[ap:SERIES]", program="[ap:PROG]")
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        owned.read("SELECT 1")
    with Store.open(relay_db) as store:
        room = Room(store)
        assert B.relay_return_evidence("[ap:SERIES]", program="[ap:PROG]", room=room) == first
        assert store.read("SELECT 1")[0][0] == 1


def test_relay_reader_errors_are_not_absent_state(relay_db, monkeypatch):
    with Store.reader(relay_db) as store:
        room = Room(store)
        monkeypatch.setattr(room, "relay_status", lambda _: {
            "ok": False, "error": {"code": "unknown_coverage", "message": "The store is unavailable."}})
        with pytest.raises(B.BookkeepingError, match="store is unavailable") as error:
            B.relay_return_evidence("[ap:SERIES]", program="[ap:PROG]", room=room)
        assert error.value.code == "unknown_coverage"


LEDGER_PROGRAM = "[ap:PROG]"
HANDOFF_WRAPPER = ("bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh "
                   "handoff '[ap:PROG]' --file /tmp/opencode/handoff.yaml")
HANDOFF_DIRECT = "python3 -B scripts/oc_handoff.py '[ap:PROG]' --file /tmp/opencode/handoff.yaml"
LEGACY_SELF_RESUME = "bash scripts/oc_self_resume.sh '[ap:PROG]'"
STEP_COMMAND = "bash scripts/oc.sh step '[ap:PAGE]' --max 3000"


def conductor_life(command):
    """One Conductor turn list: an ACT, a later closing span, then the end of that turn."""
    return [
        {"known": True, "context": 100, "tools": [
            {"tool": "wf.anchor", "verb": "point.capture", "h": {"parent_handle": LEDGER_PROGRAM}}]},
        {"known": True, "context": 110, "tools": []},
        {"known": True, "context": 120, "tools": [{"tool": "shell", "cmd": command}]},
        {"known": True, "context": 125, "tools": []},
        {"known": True, "context": 130, "tools": []},
    ]


def test_handoff_command_marks_the_ledger_boundary():
    """`oc.sh handoff` and direct `oc_handoff.py` are the closing marker; the dry run and non-closing verbs are not."""
    for command in (LEGACY_SELF_RESUME, HANDOFF_WRAPPER, HANDOFF_DIRECT):
        numbers, flag, loaded, act_kind = usage_db_phases.conductor_phases(conductor_life(command), LEDGER_PROGRAM)
        assert numbers == [2, 2, 3, 3, 4]
        assert (flag, loaded, act_kind) == (None, 100, "workflowy write")
    for command in (HANDOFF_WRAPPER + " --dry-run", HANDOFF_DIRECT + " --dry-run",
                    HANDOFF_WRAPPER + " --help", STEP_COMMAND):
        assert usage_db_phases.conductor_phases(conductor_life(command), LEDGER_PROGRAM)[0] == [2, 2, 2, 2, 2]


def test_program_alias_yields_one_return_id(tmp_path, monkeypatch):
    """One unchanged native completion, observed under the canonical program
    identity and handled on a page that names the program by UUID, is one
    return_id in returns.jsonl."""
    import oc_claude
    from test_oc_step import AliasRuntime

    monkeypatch.setattr(oc_claude, "status", lambda target: {
        "phase": "done",
        "record": {"last_input_uuid": "native-input-7",
                   "last_activity_at": "2026-12-01T05:55:00Z"},
        "last_result": {"cursor": 70},
    })
    runtime = AliasRuntime(tmp_path / "journal")
    runtime.returned_observation = B.BookkeepingRuntime.returned_observation.__get__(runtime)
    install(runtime, run_block(program=runtime.root_uuid))
    plan = asyncio.run(B.plan_step("[ap:PAGE]", runtime=runtime))
    journal = B.OperationJournal(plan, directory=runtime.journal_directory)
    original = B.seat_return_evidence("cc-worker", program="[ap:PROG]")
    B.observe_return(original, observation_file=str(journal.observation_file))
    completed = execute(runtime)
    records = [json.loads(line) for line
               in Path(completed["observations"]["path"]).read_text(encoding="utf-8").splitlines() if line.strip()]
    assert completed["outcome"] == "completed"
    assert {row["return_id"] for row in records} == {original["return_id"]}
    assert all(row["program"] == "[ap:PROG]" for row in records)
    # WO2-1(b): the canonical id is not enough — its handled record must exist,
    # so this test fails when the ordinary producer is unreachable.
    handled = [r for r in records if r["return_id"] == original["return_id"] and r.get("handled_at")]
    assert handled and handled[-1]["handler"] == "Conductor" and handled[-1]["base_session"] == "cc-conductor"
    assert all(r["program"] == "[ap:PROG]" for r in handled)


def observation_plan(rows, *, kind="full"):
    """A minimal plan for direct returned_observation calls: one matched socket."""
    tree = {"root": "[ap:PROG]", "nodes": [
        {"id": "[ap:PROG]", "ap_id": "[ap:PROG]", "parent": None, "name": "[ap:PROG] P", "note": ""},
        {"id": "[ap:OLD]", "ap_id": "[ap:OLD]", "parent": "[ap:PROG]", "name": "[ap:OLD] R", "note": ""}]}
    value = {"in_flight": rows} if kind == "full" else {
        "support": rows, "active_socket": "[ap:NONE]", "worker_sessions": []}
    return {"program": "[ap:PROG]", "context": {"tree": tree, "root": {"ap_id": "[ap:PROG]"}},
            "state": {"kind": kind, "value": value}}


@pytest.mark.parametrize("kind", ["full", "quick"])
def test_returned_observation_reaches_seat_evidence(monkeypatch, kind):
    """WO2-1(a): a matched state row without a series reaches seat_return_evidence
    exactly once, with the matched session and the canonical program."""
    calls = []
    monkeypatch.setattr(B, "seat_return_evidence",
                        lambda target, program: calls.append((target, program)) or {"seat": target, "program": program})
    row = {"socket": "[ap:OLD]", "session_id": "cc-worker"} if kind == "full" else {
        "socket": "[ap:OLD]", "session": "cc-author", "state": "running"}
    value = asyncio.run(B.BookkeepingRuntime(None).returned_observation(
        {"socket": "[ap:OLD]"}, plan=observation_plan([row], kind=kind)))
    assert calls == [("cc-worker" if kind == "full" else "cc-author", "[ap:PROG]")]
    assert value == {"seat": calls[0][0], "program": "[ap:PROG]"}


def test_returned_observation_relay_series_control(monkeypatch):
    """Control: relay-series rows keep this round's behaviour."""
    monkeypatch.setattr(B, "relay_return_evidence", lambda series, program: {"series": series, "program": program})
    value = asyncio.run(B.BookkeepingRuntime(None).returned_observation(
        {"socket": "[ap:OLD]"}, plan=observation_plan([{"socket": "[ap:OLD]", "series": "[ap:SERIES]"}])))
    assert value == {"series": "[ap:SERIES]", "program": "[ap:PROG]"}


@pytest.mark.parametrize("case", ["no session", "unmatched"])
def test_returned_observation_without_a_session_returns_none(monkeypatch, case):
    """Control: an unmatched row, or a matched row without a session, stays None."""
    monkeypatch.setattr(B, "seat_return_evidence",
                        lambda target, program: (_ for _ in ()).throw(AssertionError("The producer must not run.")))
    rows = [{"socket": "[ap:OLD]"}] if case == "no session" else [{"socket": "[ap:OTHER]", "session_id": "cc-x"}]
    value = asyncio.run(B.BookkeepingRuntime(None).returned_observation(
        {"socket": "[ap:OLD]"}, plan=observation_plan(rows)))
    assert value is None
