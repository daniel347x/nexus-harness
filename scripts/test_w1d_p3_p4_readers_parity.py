"""W1-D T, F3: real reader acquisition and preserved specialized native detail.

Contract: T938KJ section 6 W1-D, ZHDPVE and QNZU3R Dispositions 1-10.
REUSED_CONTROLS names existing tests, not new copies of their assertions. Those
tests and C's immutable T supply the deliberately unchanged behavior evidence.
Exact-SID rich copies, program records, unbog and uncaptured keep their owners.
"""
from __future__ import annotations

import asyncio
from collections import Counter
from copy import deepcopy
import json
import sqlite3
from types import SimpleNamespace

import pytest

from engine.meta import index, rules
from engine.room import Room
from engine.seats import Seats
from engine.store import FILE_NAME
from test_history_reader_parts import history_db
from test_w1c_p3_acceptance import private_scene
from test_w1d_p1_host_conductor_h02 import IDS, P, S, T0, WORKERS, scene
from test_w1d_p2_engage_view_turn_end import display_window, wire_sources


# Run these exact existing controls when collecting T's baseline; never clone
# the cases into this file or rerun C's unchanged 273-case state matrix.
REUSED_CONTROLS = {
    "D2.02": ("scripts/test_oc_engage.py::test_an_unreadable_source_is_unknown_never_a_guess",),
    "D2.06": (
        "scripts/test_oc_running_json.py::Envelope::test_managers_are_included_counted_and_flagged",
        "scripts/test_oc_running_json.py::Envelope::test_usage_fields_and_seat_role_preference",
        "scripts/test_oc_running_json.py::Envelope::test_unknown_sources_are_notes_and_partial_never_guesses",
    ),
    "D3.03": (
        "scripts/test_oc_peek.py::test_peek_agy_sid_skips_opencode_claude_hydrates_lazily_and_supports_wait_steer",
        "scripts/test_oc_search.py::test_search_agy_sid_tools_grep_changes_offline_and_index_parity",
        "scripts/test_history_reader_parts.py::test_search_reads_parts_before_literal_prefilter_and_counts_tools",
    ),
    "D3.04": (
        "scripts/test_history_reader_parts.py::test_now_reads_newest_parts_with_existing_type_filter_and_limit",
        "scripts/test_history_reader_parts.py::test_story_reads_parts_in_full_hour_and_round_lead_in",
        "scripts/test_oc_view_now.py::test_u06_l5_boom_agy_newest_messages_a3_busy_latest_error_a4_and_view_readers",
    ),
    "D3.08": (
        "scripts/test_oc_telemetry_agy.py::test_hooks_become_steps_with_the_calls_the_rules_read",
        "scripts/test_oc_telemetry_agy.py::test_phase_run_measures_a_neon_session_like_the_other_backends",
        "scripts/test_oc_telemetry_agy.py::test_a_neon_session_with_no_hooks_is_unavailable_never_empty",
    ),
    "D4.02": (
        "scripts/test_oc_seal_status.py::test_sealed_now_is_program_cores_lifecycle_over_the_index_and_the_pointers_note",
        "scripts/test_oc_pause.py::test_status_prints_program_cores_answer_and_the_record_and_writes_nothing",
    ),
    "D4.05": (
        "scripts/test_oc_launch_antigravity.py::test_agy_dead_before_input_excuses_a_closed_neon_start_the_claude_rule_does_not",
        "scripts/test_oc_launch_antigravity.py::test_self_resume_does_not_clash_on_a_dead_preinput_agy_start",
        "scripts/test_oc_launch_antigravity.py::test_self_resume_still_refuses_a_live_unignited_agy_label",
        "scripts/test_oc_launch_antigravity.py::test_reconcile_handoff_replaces_an_agy_start_dead_before_input",
    ),
    "D4.09": (
        "scripts/test_oc_unbog.py::test_json_open_count_pages_the_live_list_and_excludes_only_proved_gone",
        "scripts/test_oc_unbog.py::test_show_prints_the_host_pid_each_blocker_and_the_managers",
    ),
    "D4.10": (
        "scripts/test_uncaptured.py::test_never_and_stale_rows_grouped_by_program",
        "scripts/test_uncaptured.py::test_scan_names_ids_neither_database_knows",
        "scripts/test_uncaptured.py::test_databases_are_opened_read_only",
    ),
    "D4.15": (
        "scripts/test_neon_quota_meter.py::test_error_info_in_log_fixture_and_host_verb_closes_neon_and_keeps_url_local",
        "scripts/test_neon_quota_meter.py::test_signed_out_account_projects_full_after_reset_only_after_reset_and_never_shows_reading",
        "scripts/test_oc_posture.py::test_neon_estimate_uses_the_existing_band_math",
        "scripts/test_oc_posture.py::test_historical_posture_never_reads_todays_neon_estimate",
    ),
    "D4.17": (
        "scripts/test_oc_registry_parts.py::test_an_archive_split_into_parts_reads_exactly_as_one_archive",
        "scripts/test_oc_registry_parts.py::test_a_part_that_left_workflowy_is_read_by_handle_and_one_that_cannot_be_read_is_named",
    ),
}


@pytest.mark.parametrize("backend", IDS)
@pytest.mark.parametrize("worker", [None, "all"], ids=["holder", "workers"])
def test_d3_01_d3_03_peek_selection_uses_room_and_retains_linked_workers(scene, monkeypatch, backend, worker):
    """D3.01/D3.03 migration: selection changes; existing lossless copy controls remain applicable."""
    import oc_peek
    state = scene(backend=backend, extra=21)
    wire_sources(state, monkeypatch)
    monkeypatch.setattr(oc_peek, "archived_sessions", lambda *args, **kwargs: [])
    args = SimpleNamespace(sid=None, program=P, worker=worker)
    selected = asyncio.run(oc_peek.select_sessions(args, deepcopy(state.native), {}))
    expected = set(state.cards) - {state.sid} if worker else {state.sid}
    assert {s["id"] for s in selected} == expected
    state.require("program", "holder", "sessions", scenario="D3.01/D3.03")


@pytest.mark.parametrize("boundary", ["membership", "neon-discovery"])
def test_d3_02_search_program_selection_uses_room_not_titles(scene, monkeypatch, boundary):
    """D3.02 migration: native transport metadata cannot substitute for canonical program membership."""
    import oc_search
    state = scene()
    wire_sources(state, monkeypatch)
    args = SimpleNamespace(program=P, sid=None, title=None, agent=None, since=None)
    if boundary == "membership":
        assert oc_search.of_program(state.native[0], args, meta=state.meta)
        outsider = {"id": "ses_outside", "title": f"{P} is only mentioned in this title", "metadata": {}}
        assert not oc_search.of_program(outsider, args, meta=state.meta)
    else:
        found = oc_search.agy_sessions(args)
        assert state.sid in found
    state.require("program", "sessions", scenario="D3.02")


@pytest.mark.parametrize("backend", IDS)
def test_d3_05_boom_members_are_fresh_room_readings(scene, monkeypatch, backend):
    """D3.05 migration: a native collection is no longer the boom's independent liveness authority."""
    import oc_view_run
    state = scene(backend=backend, phase="unknown", workers=False)
    wire_sources(state, monkeypatch)
    found = oc_view_run._members_now(deepcopy(state.native))
    assert len(found) == 1 and found[0]["id"] == state.sid
    assert str(found[0].get("status") or "").casefold() == "unknown"
    state.require("session", scenario="D3.05", fresh=True)


def test_d3_05_source_label_does_not_call_explicit_unknown_live():
    """D3.05 migration: this pure projection has an exact disposition, not an extra Room opener."""
    from oc_view_sources import _liveness
    assert _liveness({"id": IDS["antigravity"], "status": "unknown"}) == "unknown", (
        "D3.05: The boom labels an explicitly unknown session as live."
    )


@pytest.mark.parametrize("status", ["gone", "ended", "not_found"])
def test_chain1_f3_terminal_status_is_ended_unless_the_row_is_actually_trimmed(status):
    """Terminal status wording is distinct from both positive liveness and History trimming."""
    from oc_view_sources import _liveness

    member = {"id": IDS["opencode"], "status": status}
    assert _liveness(member) == "ended"
    assert _liveness({**member, "trimmed": True}) == "trimmed"


@pytest.mark.parametrize("backend", IDS)
@pytest.mark.parametrize("phase, expected", [("gone", "ended"), ("unknown", "unknown")])
def test_chain1_f3_room_members_keep_ended_and_unknown_out_of_busy_selection(scene, monkeypatch, backend, phase, expected):
    """Carry real Room evidence through acquisition, wording and the always-listed busy selection."""
    import oc_view_run
    import oc_view_sources as sources

    state = scene(backend=backend, phase=phase, workers=False)
    wire_sources(state, monkeypatch)
    [member] = oc_view_run._members_now(deepcopy(state.native))
    calls = state.require("session", scenario="Chain 1 F3", fresh=True)
    assert calls[-1][3]["data"]["state"] == ("ended" if phase == "gone" else "unknown")
    assert member["status"] == ("gone" if phase == "gone" else "unknown")
    assert sources._liveness(member) == expected
    assert "status" not in state.native[0]

    shown = sources.session_lines([member], [], now=T0 + sources.LIVE_SECONDS + 100)
    [row] = [row for row in shown["rows"] if row["kind"] == "session"]
    assert row["fields"][0]["qualifiers"]["liveness"] == expected
    assert "live busy" not in "\n".join(shown["lines"])
    assert "trimmed" not in row["fields"][0]["note"]

    # An old helper has no other route into the always-listed set: listing it would prove busy was set.
    helper = {**member, "title": "Fixture helper", "metadata": {"kind": "helper", "row": "HELPER"}}
    selected = sources.session_lines([helper], [], now=T0 + sources.LIVE_SECONDS + 100)
    assert selected["counts"]["listed"] == 0
    assert selected["counts"]["helpers"] == 1
    assert not any(row["kind"] == "session" for row in selected["rows"])


@pytest.mark.parametrize("answer", [
    {"data": {"state": "ended", "phase": "done"}, "error": None},
    {"data": {"state": "open", "phase": "gone"}, "error": None},
    {"data": None, "error": {"code": "not_found"}},
], ids=["ended", "gone-phase", "not-found"])
def test_chain1_f3_terminal_room_projections_are_gone_not_idle_or_busy(monkeypatch, answer):
    """A gone phase and a missing canonical row follow the same terminal path as an ended lifecycle."""
    from contextlib import contextmanager
    import oc_meta
    import oc_view_run
    import oc_view_sources as sources

    @contextmanager
    def open_room():
        yield SimpleNamespace(session=lambda *args, **kwargs: deepcopy(answer))

    monkeypatch.setattr(oc_meta, "open_room", open_room)
    [member] = oc_view_run._members_now([{"id": IDS["opencode"]}])
    assert member["status"] == "gone"
    assert sources._liveness(member) == "ended"
    [row] = sources.session_lines([member], [])["rows"]
    assert row["fields"][0]["qualifiers"]["liveness"] == "ended"


def test_d3_06_compact_room_and_rich_copy_share_the_real_non_recursive_backend(scene, monkeypatch, history_db):
    """D3.06 preserved: native reasoning/metadata remain in rich copies, not invented compact fields."""
    import oc_claude_view as cv
    from oc_client import msg_text
    _, expected, _, _ = history_db
    state = scene(backend="opencode", phase="unknown", workers=False)
    wire_sources(state, monkeypatch)
    state.messages = {state.sid: deepcopy(expected)}
    rich = cv.conversation(state.sid)
    assert rich["messages"] == expected
    assert any(p.get("type") == "reasoning" for m in rich["messages"] for p in m.get("content", []))
    answer = state.room.turns(state.sid, body=True)
    assert answer["error"] is None and answer["data"]["copy"] == "live"
    assert [item["message_id"] for item in answer["items"]] == [m["id"] for m in expected]
    assert [item["text"] for item in answer["items"]] == [msg_text(m) for m in expected]
    assert next(i for i in answer["items"] if i["message_id"] == "opening")["tools"][0]["state"][
        "content"][0]["text"] == "split output"
    # An exact readable SID copy is not prohibited by unknown lifecycle.
    assert state.room.session(state.sid, index_only=True)["data"]["state"] == "unknown"


@pytest.mark.parametrize("backend", IDS)
def test_d3_06_unavailable_copy_is_explicit_at_the_real_facade(scene, monkeypatch, backend):
    """D3.06 preserved: no fake conversation function hides a missing copy or mutual recursion."""
    import oc_agy
    import oc_claude_view as cv
    import oc_client
    state = scene(backend=backend, workers=False)
    wire_sources(state, monkeypatch)
    monkeypatch.setattr(oc_client, "oc_messages", state.unavailable)
    monkeypatch.setattr(oc_agy, "connect", state.unavailable)
    monkeypatch.setattr(cv, "transcript_path", lambda *args, **kwargs: None)
    with pytest.raises(cv.CopyUnavailable):
        cv.conversation(state.sid)
    answer = state.room.turns(state.sid, body=True)
    assert answer["error"]["code"] == "copy_unavailable" and answer["items"] is None
    assert answer["stale"]


def inventory_over(state, tmp_path):
    """A real native metadata database; canonical membership still comes from the real scene."""
    import oc_telemetry
    path = tmp_path / "opencode.db"
    with sqlite3.connect(path) as con:
        con.execute("CREATE TABLE session_v2(id TEXT, title TEXT, agent TEXT, metadata TEXT, parent_id TEXT,"
                    "time_created INTEGER, time_updated INTEGER, directory TEXT)")
        for s in state.native:
            if s["id"].startswith("ses_"):
                con.execute("INSERT INTO session_v2 VALUES (?,?,?,?,?,?,?,?)", (
                    s["id"], s["title"], s["agent"], json.dumps(s["metadata"]), s["parentID"],
                    s["time"]["created"], s["time"]["updated"], s["location"]["directory"],
                ))
    result = oc_telemetry.Inventory(path, tmp_path / "absent-host.db")
    result.meta = state.meta
    result.host = {sid: deepcopy(raw) for sid, raw in state.raw.items() if sid.startswith("cc-")}
    return result


@pytest.mark.parametrize("question", ["program", "socket", "neon-exact"])
def test_d3_07_telemetry_uses_room_selection_and_keeps_native_metadata(scene, tmp_path, question):
    """D3.07 migration: the native metadata adapters remain, but they do not own member selection."""
    state = scene(extra=21)
    inv = inventory_over(state, tmp_path)
    try:
        if question == "program":
            found = inv.program(P)
            assert {s["sid"] for s in found} == set(state.cards)
            assert next(s for s in found if s["sid"] == WORKERS["antigravity"])["parent"] == state.sid
            state.require("program", "sessions", scenario="D3.07")
        elif question == "socket":
            found = inv.by_socket({S})
            assert {s["sid"] for s in found} == set(state.cards) - {state.sid}
            state.require("socket", scenario="D3.07")
        else:
            found = inv.get(state.sid)
            assert found["sid"] == state.sid and found["agent"] == state.raw[state.sid]["agent"]
            assert found["model"] == state.raw[state.sid]["model"]
            state.require("session", scenario="D3.07")
    finally:
        inv.con.close()


@pytest.mark.parametrize("phase, clear", [("running", False), ("unknown", False), ("done", True)])
def test_d4_01_seal_acquires_room_and_preserves_busy_vs_cannot_verify(scene, monkeypatch, phase, clear):
    """D4.01 migration: no seal act is performed; the real quiescence acquisition is exercised."""
    import oc_seal
    state = scene(phase=phase, workers=False)
    wire_sources(state, monkeypatch)
    result, notes, blockers = oc_seal.quiescence(state.registry, P, meta=state.meta)
    assert result is clear
    if phase == "unknown":
        assert any("cannot verify" in b or "not sealing blind" in b for b in blockers)
    elif phase == "running":
        assert any("busy" in b for b in blockers)
    state.require("program", scenario="D4.01", fresh=True)
    state.require("session", scenario="D4.01", fresh=True)


def recorded_watch(state, tmp_path, monkeypatch):
    """Use the real Switchboard owner and persist its existing Meta claim for the diagnostic reader."""
    from engine.switchboard import Switchboard, owned_watch_counts
    board = Switchboard(state.store, meta=state.meta)
    board.on(program=P, by="fixture", why="The fixture program is watched.", now=T0)
    board.watch("ses_w1dwatched", program=P, owner=f"session:{state.sid}", by=state.sid, now=T0)
    count = owned_watch_counts(store=state.store, meta=state.meta)[state.sid]
    assert count == 1
    row = index.session(state.store, state.sid)
    with state.store.write("meta") as tx:
        index.put_sessions(tx, [{**row, "facts": {**row["facts"], "watched": count}}])
    folder = tmp_path / "watch-engine"
    folder.mkdir()
    state.store.backup(folder / FILE_NAME)
    monkeypatch.setenv("OC_ENGINE_DIR", str(folder))


@pytest.mark.parametrize("backend", ["claude", "antigravity"])
def test_d4_13_recorded_watch_waiting_survives_room_canonical_done(scene, tmp_path, monkeypatch, backend):
    """D4.13: Room and turn readers share effective waiting while the stored native card stays done."""
    import seat_turn
    import session_card
    state = scene(backend=backend, workers=False)
    wire_sources(state, monkeypatch)
    recorded_watch(state, tmp_path, monkeypatch)
    reading = state.room.session(state.sid, index_only=True)["data"]
    assert reading["phase"] == "waiting" and reading["watched_count"] == 1
    assert session_card.phase(index.session(state.store, state.sid)["facts"]["card1"]) == "done"
    state.reset()
    sid, found_backend, turn = seat_turn.read_state(state.sid)
    assert sid == state.sid and found_backend == backend
    assert turn.phase == "waiting" and turn.live is True
    assert any("watch" in why for why in turn.reasons)
    state.require("session", scenario="D4.13", fresh=True)


def test_d4_03_freeze_retains_uncertainty_hold_without_claiming_idle(scene, monkeypatch):
    """D4.03 migration: the old cut-hold Boolean is not an affirmative runtime-liveness field."""
    import oc_freeze
    state = scene(silent=("antigravity",), workers=False)
    wire_sources(state, monkeypatch)
    found = oc_freeze.live_sessions(P, state.registry)
    [reading] = [r for r in found["sessions"] if r["id"] == state.sid]
    assert reading["live"] is True, "D4.03: Unknown Room evidence was treated as quiet for a cut."
    assert any(word in reading["why"].casefold() for word in ("unknown", "unclear", "cannot verify"))
    assert found["readable"] is False
    state.require("program", "session", "sessions", scenario="D4.03")


@pytest.mark.parametrize("backend", IDS)
@pytest.mark.parametrize("phase", ["done", "unknown", "gone", "silent"])
def test_d4_04_self_resume_uses_fresh_room_holder_without_native_liveness_fallback(scene, monkeypatch, backend, phase):
    """D4.04 migration: native diagnostics cannot revive the canonical unknown or ended predecessor."""
    import oc_launch
    state = scene(backend=backend, phase="done" if phase == "silent" else phase,
                  silent=(backend,) if phase == "silent" else (), workers=False)
    wire_sources(state, monkeypatch)
    if phase == "done":
        assert asyncio.run(oc_launch.self_resume_predecessor(P, state.registry)) == state.registry[0]
    else:
        with pytest.raises((SystemExit, rules.ConductorUnknown)):
            asyncio.run(oc_launch.self_resume_predecessor(P, state.registry))
    state.require("holder", scenario="D4.04", fresh=True)


@pytest.mark.parametrize("backend", IDS)
def test_d4_06_manager_caller_acquisition_uses_room_and_keeps_program_reply_address(scene, monkeypatch, backend):
    """D4.06 migration: caller identity remains a projection, canonical acquisition is not bypassed."""
    import oc_managers
    state = scene(backend=backend, workers=False)
    wire_sources(state, monkeypatch)
    variable = {"claude": "CC_CONTEXT_EXECUTION_ID", "antigravity": "AGY_CONTEXT_EXECUTION_ID",
                "opencode": "OPENCODE_SESSION_ID"}[backend]
    who = oc_managers.caller_identity({variable: state.sid}, runtime=backend, convs={}, ok={})
    assert who["conversation"] == state.sid and who["kind"] == "conductor"
    assert who["reply"] == f"program:{P}" and who["manager"] is False
    state.require("session", "program", "holder", scenario="D4.06")


@pytest.mark.parametrize("backend", IDS)
def test_d4_06_manager_directory_collects_room_identity_not_only_runtime_roles(scene, monkeypatch, backend):
    """D4.06 migration: preserve the Manager directory's per-backend metadata while using canonical state."""
    import oc_managers
    state = scene(backend=backend, workers=False)
    sid = state.sid
    raw = state.raw[sid]
    raw.update(role="Manager", title="Manager-Session-400", program=None)
    raw["labels"] = {"title": "Manager-Session-400", "manager_session": "400",
                     "kind": "manager", "lifetime_class": "manager"}
    state.native[0].update(title="Manager-Session-400", agent="manager")
    state.native[0]["metadata"] = {"kind": "manager", "manager_session": "400"}
    if backend == "claude":
        state.feeds["claude"].put(raw)
    elif backend == "antigravity":
        state.agy_host.put(sid, **{k: v for k, v in raw.items() if k not in ("id", "execution_id")})
    else:
        state.feeds["opencode"].write(state.native[0])
    row = index.session(state.store, sid)
    with state.store.write("meta") as tx:
        index.put_sessions(tx, [{**row, "program": None, "kind": "manager", "role": "manager",
                                "title": "Manager-Session-400",
                                "facts": {**row["facts"], "role": "Manager", "labels": raw["labels"]}}])
    wire_sources(state, monkeypatch)
    import oc_meta
    monkeypatch.setattr(oc_managers, "_opened_room", oc_meta.open_room)
    monkeypatch.setattr(oc_managers, "_pane_readers", lambda notes: ({sid: "Manager-Session-400"},
                                                                  lambda path: None, {sid: "400"}))
    records = [deepcopy(raw)] if backend == "claude" else []
    convs, coverage, notes = oc_managers.read_conversations(records=records)
    assert sid in convs and convs[sid]["backend"] == backend and convs[sid]["numbers"] == ["400"]
    assert coverage[backend] is True
    state.require("sessions", "session", scenario="D4.06")


def test_d4_07_manager_standing_keeps_one_real_health_evaluation_per_role(private_scene, monkeypatch):
    """D4.07 preserved: add only the single-evaluator observation not C's duplicated health matrix."""
    import oc_managers
    seats, now, _ = private_scene()
    calls = []
    original = Seats.health

    def counted(owner, role, **kwargs):
        answer = original(owner, role, **kwargs)
        calls.append((role, kwargs, answer))
        return answer

    monkeypatch.setattr(Seats, "health", counted)
    shown = oc_managers.read_standing(now=now)
    assert "error" not in shown
    assert Counter(role for role, _, _ in calls) == Counter({role: 1 for role in seats.roles.roles})
    for role, kwargs, answer in calls:
        callback = kwargs["holder_live"]
        assert callback.__self__.store.path == seats.store.path
        assert shown["roles"][role]["state"] == answer.state
        assert shown["roles"][role]["facts"] == answer.facts


def test_d4_08_snapshot_acquires_room_while_retaining_trees_and_report_pointers(scene, monkeypatch):
    """D4.08 migration: the snapshot keeps full root/accounting metadata outside compact Room answers."""
    import oc_seal_ledger
    import oc_sessions
    state = scene(phase="unknown")
    wire_sources(state, monkeypatch)

    class WF:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def read_note(self, handle):
            assert handle == P
            return f"{P} Fixture program #prog-root #oc-persist", (
                "```yaml\nprogram_interface:\n  sessions:\n    - number: 7\n"
                f"      execution: {{backend: antigravity, id: {state.sid}}}\n"
                '      report: "[ap:REPRT1]"\n```\n'
            )

    monkeypatch.setattr(oc_sessions, "Workflowy", WF)
    monkeypatch.setattr(oc_sessions, "_account_session", lambda session: session)
    monkeypatch.setattr(oc_seal_ledger, "read", lambda: {})
    progs, rest, states, coverage = asyncio.run(
        oc_sessions.programs_from_meta(deepcopy(state.native), [P], meta=state.meta))
    [program] = progs
    assert program.handle == P and rest == []
    assert program.persisted and program.report_of_n == {7: "[ap:REPRT1]"}
    assert states[state.sid] == "UNKNOWN"
    assert program.conductor_status == rules.ConductorStatus.UNKNOWN
    state.require("program", scenario="D4.08")


@pytest.mark.parametrize("silent", [False, True], ids=["known-busy", "unread-coverage"])
def test_d4_11_strands_uses_room_for_only_its_opencode_busy_query(scene, monkeypatch, silent):
    """D4.11 migration: keep the detector's domain, and do not convert unread coverage into idle."""
    import oc_strands
    state = scene(backend="opencode", phase="running", silent=("opencode",) if silent else (), workers=False)
    if silent:
        with pytest.raises(oc_strands.Unreadable):
            oc_strands.busy_sessions(lambda *args, **kwargs: {state.sid: {}})
    else:
        assert oc_strands.busy_sessions(lambda *args, **kwargs: {state.sid: {}}) == {state.sid}
    state.require("sessions", "session", scenario="D4.11")


@pytest.mark.parametrize("backend", IDS)
@pytest.mark.parametrize("phase", ["done", "unknown", "gone", "silent"])
def test_d4_12_standing_reads_room_state_with_native_diagnostics(scene, monkeypatch, backend, phase):
    """D4.12 migration: retain the existing SessionReading shape, not a second phase evaluator."""
    import oc_standing
    state = scene(backend=backend, phase="done" if phase == "silent" else phase,
                  silent=(backend,) if phase == "silent" else (), workers=False)
    wire_sources(state, monkeypatch)
    found = oc_standing.read_session(state.sid)
    if phase in ("unknown", "silent"):
        assert found.alive is None
    elif phase == "gone":
        assert found.alive is False and found.can_resume is False
    else:
        assert found.alive is True
    state.require("session", scenario="D4.12", fresh=True)


@pytest.mark.parametrize("backend", IDS)
@pytest.mark.parametrize("phase", ["done", "unknown", "gone", "silent"])
def test_d4_13_seat_state_keeps_its_wire_shape_and_uses_room(scene, monkeypatch, capsys, backend, phase):
    """D4.13 migration: parsing and diagnostics stay in read_state; Room supplies canonical phase."""
    import oc_seat
    state = scene(backend=backend, phase="done" if phase == "silent" else phase,
                  silent=(backend,) if phase == "silent" else (), workers=False)
    wire_sources(state, monkeypatch)
    code = oc_seat.cmd_state(SimpleNamespace(sid=state.sid, json=True))
    shown = json.loads(capsys.readouterr().out)
    assert set(shown) == {"schema", "session", "backend", "phase", "live", "owner",
                          "resumable", "delivery_attention", "error", "reasons"}
    assert shown["schema"] == "seat-state/1" and shown["session"] == state.sid
    expected = "unknown" if phase == "silent" else phase
    assert shown["phase"] == expected and shown["backend"] == backend
    assert code == (5 if expected == "unknown" else 0)
    if expected == "unknown":
        assert shown["live"] is None and shown["resumable"] is False
    state.require("session", scenario="D4.13", fresh=True)


@pytest.mark.parametrize("backend", IDS)
def test_d4_13_seat_info_shares_room_state_without_losing_independent_proxy_diagnostics(
        scene, monkeypatch, capsys, backend):
    """D4.13 migration: the real info acquisition runs before native metadata formatting."""
    import oc_agy
    import oc_claude
    import oc_relay_marker
    import oc_seat
    state = scene(backend=backend, phase="unknown", workers=False)
    wire_sources(state, monkeypatch)
    monkeypatch.setattr(oc_agy, "info", lambda *args, **kwargs: None)
    monkeypatch.setattr(oc_claude, "info", lambda *args, **kwargs: None)
    monkeypatch.setattr(oc_seat, "proxy_retry_state", lambda sid: None)
    monkeypatch.setattr(oc_relay_marker, "info_lines", lambda *args, **kwargs: ["Fixture proxy observation."])
    assert oc_seat.cmd_info(SimpleNamespace(sid=state.sid, relay=False, diagnostics=False, tail=0)) == 0
    text = capsys.readouterr().out
    assert state.sid in text and "unknown" in text.casefold()
    if backend == "opencode":
        assert text.index("Fixture proxy observation.") < text.index(state.sid)
    state.require("session", scenario="D4.13", fresh=True)


@pytest.mark.parametrize("phase", ["running", "unknown"])
def test_d4_14_posture_uses_room_backed_now_and_keeps_positive_witnesses(scene, monkeypatch, phase):
    """D4.14 migration: no quota or accounting code is replaced by the session reader change."""
    import oc_pins
    import oc_posture
    import oc_seal_ledger
    state = scene(phase=phase, workers=False)
    wire_sources(state, monkeypatch)
    monkeypatch.setattr(oc_pins.SessionPins, "all", lambda self: {})
    monkeypatch.setattr(oc_seal_ledger, "read", lambda: {})
    found, error = oc_posture.read_view()
    assert P in found, error
    assert (state.sid in found[P]["busy_sessions"]) is (phase == "running")
    state.require("program", "sessions", "session", scenario="D4.14")


def test_d4_16_relay_finds_the_newest_neon_socket_member_through_room(scene, monkeypatch):
    """D4.16 migration: native source lists cannot hide the newest Neon member of a socket."""
    import oc_relay
    import oc_seat
    state = scene()
    wire_sources(state, monkeypatch)
    monkeypatch.setattr(oc_seat.oc_claude, "sessions_on_socket", lambda handle: [
        deepcopy(s) for s in state.native if s["id"].startswith("cc-") and s["metadata"].get("socket") == handle])
    found = oc_relay.Runtime().find_session(S)
    assert found.status == "available" and found.value == WORKERS["antigravity"], (
        "D4.16: Relay socket discovery did not include the newest Neon member."
    )
    state.require("socket", scenario="D4.16")


@pytest.mark.parametrize("fault", [None, "not-accepted", "not-durable", "wrong-input", "wrong-execution"],
                         ids=["accepted", "not-accepted", "not-durable", "wrong-input", "wrong-execution"])
def test_d4_16_neon_first_input_uses_exact_native_admission_evidence(scene, monkeypatch, fault):
    """D4.16 migration/preserved negatives: phase or occupancy alone never proves an accepted input."""
    import oc_agy
    import oc_relay
    state = scene(phase="running", workers=False)
    host = wire_sources(state, monkeypatch)
    mid = "77777777-7777-4777-8777-777777777777"
    state.raw[state.sid]["last_input_uuid"] = mid
    receipt = {"execution_id": state.sid, "message_uuid": mid, "accepted": True, "durable": True,
               "accepted_at": T0, "status": "accepted"}
    if fault == "not-accepted":
        receipt["accepted"] = False
    elif fault == "not-durable":
        receipt["durable"] = False
    elif fault == "wrong-input":
        receipt["message_uuid"] = "88888888-8888-4888-8888-888888888888"
    elif fault == "wrong-execution":
        receipt["execution_id"] = IDS["claude"]
    state.receipts = {(state.sid, mid): receipt}
    original = host.call

    def call(method, **params):
        if method == "antigravity" and params.get("operation") == "receipt":
            return deepcopy(receipt)
        return original(method, **params)

    monkeypatch.setattr(host, "call", call)
    found = oc_relay.Runtime().first_input_witness(state.sid)
    assert set(found) == {"present", "id", "read"}
    assert found["present"] is (fault is None), "D4.16: Neon native admission evidence was not read correctly."
    if fault is None:
        assert found["id"] == mid
    else:
        assert found["id"] is None


def test_d4_17_optimizer_migrates_membership_holder_and_state_not_its_native_timing_owners(scene, monkeypatch):
    """D4.17 migration: full registry/archive preservation is supplied by the named existing controls."""
    import oc_optimizer
    state = scene(backend="opencode", phase="running", workers=False)
    wire_sources(state, monkeypatch)
    found = oc_optimizer.program_facts(P, fresh=True, known=[state.sid])
    assert "error" not in found
    assert found["handle"] == P and found["conductor"]["session"] == state.sid
    assert any(row["sid"] == state.sid for row in found["passes"])
    assert set(found) >= {"activity", "declared", "lifecycle", "first_started", "last_active"}
    state.require("program", "holder", scenario="D4.17")
