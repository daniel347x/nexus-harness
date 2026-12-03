"""U4 · the relay's records · G3: compact decision-first reports and explicit arming.

Each test drives the real serializer and publisher and their emitted notes,
with only the external Workflowy/seat boundary replaced by a recording
transport. Fixtures use explicit temporary roots, never a HOME assignment.
U2's packet selector (relay_piece_checks.py) has landed, so the
checker-selection test drives its packet against this projection.
"""
import copy
import json
import os

import pytest
import yaml

import oc_relay as R
from test_relay_prescreen_records import fence_value
from test_relay_records import (RecordingRuntime, addendum, arm, evaluation_payload, fenced,
                                git_repo, header, landed_leg, piece, plan, summary_fences)

LONG = "CLAIM-RAW-" + "z" * 200000


@pytest.fixture
def closed_series(tmp_path, monkeypatch):
    """A real owner-driven compact series: two legs, evaluations with evidence, one close."""
    marker = "U4-G3-MARKER"
    command = f"printf '{marker}'; head -c 100000 /dev/zero | tr '\\0' z"
    pieces = [piece("P1", done_when=[{"id": "P1.1", "kind": "test", "run": command,
                                      "expect": {"exit": 0}}]),
              piece("P2"), piece("P3")]
    for item in pieces:
        item["tests"] = []
    work = git_repo(tmp_path)
    runtime = RecordingRuntime(pieces, worktree=work, tmp=tmp_path)
    store = arm(tmp_path, monkeypatch, runtime, real_prescreen=True)
    assert R.owner(store, runtime=runtime) == 0
    return store, runtime, marker


def report_summary(runtime, handle):
    note = runtime.notes[handle]
    return yaml.safe_load([fence for fence in R.yaml_fences(note)
                           if fence.body.partition("\n")[0].rstrip() == "series_report:"][0].body)["series_report"]


def report_detail(runtime, summary):
    handle = summary["report"]["handle"]
    note = runtime.notes[handle]
    assert R.relay_identity(note, "relay_record")["key"] == summary["report"]["key"]
    return yaml.safe_load([fence for fence in R.yaml_fences(note)
                           if fence.body.partition("\n")[0].rstrip() == "series_report:"][0].body)


def test_decision_first_report_has_one_compact_row_per_leg(tmp_path, monkeypatch, closed_series):
    store, runtime, marker = closed_series
    state = store.read()
    # Held causes under another exit, a pre-evaluation stop, and histories to preserve.
    state["legs"][0]["evaluations"][0]["result"].update(
        action="stop", reason="check_due", complete=True,
        causes=[{"id": "C14a", "status": "stop", "reason": "check_due", "detail": "P1 · doubt",
                 "data": [{"piece": "P1", "detail": "P1 · doubt: departure"}]}])
    state["legs"].append({"leg": 3, "socket": "[ap:LEG3]", "header": header(), "session": "ses_leg3",
                          "phase": "landed", "agent": "cheap-one", "start": R.utc_now(), "end": R.utc_now(),
                          "checks": [{"id": "W2", "status": "stop", "reason": "stalled", "detail": "stalled 40m",
                                      "data": {"stalled": True, "minutes": 40}}],
                          "attempts": [{"agent": "cheap-one", "session": "ses_leg3", "start": 1,
                                        "status": "provider_error", "detail": "first turn failed"}],
                          "switches": [{"from": "cheap-one", "to": "cheap-two"}], "credited": False})
    state.update(reopen_orders=[{"piece": "P2", "ruling": "[ap:DECISION]", "check": "[ap:CHECK]"}],
                 ordered_hand_ups=[{"piece": "P3", "reason": "beyond the seat", "ruling": "[ap:DECISION]"}],
                 acceptance_recordings=[{"kind": "rerecorded", "head": state["head"], "ruling": "[ap:D]",
                                         "paths": [{"path": "scripts/x.py", "old_sha256": "a", "new_sha256": "b"}]}],
                 pending={"P3": "handed up"}, unstarted_step_ups=[{"piece": "P3", "reason": "wait"}])
    store.update(lambda current: current.update(
        legs=state["legs"], reopen_orders=state["reopen_orders"], ordered_hand_ups=state["ordered_hand_ups"],
        acceptance_recordings=state["acceptance_recordings"], pending=state["pending"],
        unstarted_step_ups=state["unstarted_step_ups"]))
    handle = R.write_report(store, runtime, {"reason": "cap_reached",
                                             "detail": "C17 · cap_reached · pieces remain", "code": 3})
    summary = report_summary(runtime, handle)

    assert list(summary) == ["exit", "audit", "clean", "then", "series_result",
                             "check_due", "reopen_orders", "ordered_hand_ups", "acceptance_recordings",
                             "pending_hand_up", "unstarted_step_ups", "pieces", "judgment", "totals",
                             "series", "cast", "prescreen", "report", "legs"]
    assert summary["exit"]["reason"] == "cap_reached"
    assert summary["series_result"] is None  # the missing series result
    assert summary["check_due"] and summary["check_due"][0]["pieces"][0]["piece"] == "P1"
    assert summary["reopen_orders"][0]["ruling"] == "[ap:DECISION]"
    assert summary["ordered_hand_ups"][0]["piece"] == "P3" and summary["pending_hand_up"] == {"P3": "handed up"}
    assert summary["unstarted_step_ups"] and summary["acceptance_recordings"][0]["kind"] == "rerecorded"
    assert summary["prescreen"]["blind"] == state["prescreen"]
    assert summary["prescreen"]["open"] == state["prescreen_run"]["open_handle"]
    # One logical row per source leg; no command body copied anywhere into the summary.
    assert [row["leg"] for row in summary["legs"]] == [1, 2, 3]
    assert marker not in runtime.notes[handle] and "z" * 4096 not in runtime.notes[handle]
    for row in summary["legs"]:
        assert "attempts" not in row and "switches" not in row and "helpers" not in row
        for check in row["checks"]:
            assert set(check) == {"id", "status", "reason"}
    # The pre-evaluation stop's W2 body is preserved in the detail, with its statuses on the row.
    stalled = summary["legs"][2]
    assert stalled["checks"] == [{"id": "W2", "status": "stop", "reason": "stalled"}]
    assert stalled["evaluations"] == []
    # Every evidence pointer resolves: evaluation receipts and the report detail.
    detail = report_detail(runtime, summary)
    for row in summary["legs"]:
        for pointer in row["evaluations"]:
            note = runtime.notes[pointer["evidence"]["handle"]]
            assert R.relay_identity(note, "relay_record")["key"] == pointer["evidence"]["key"]
            assert pointer["written"] is True
    # All non-summary values remain in the backing detail, with big check bodies as refs.
    detail_legs = detail["series_report"]["legs"]
    assert detail_legs[2]["attempts"][0]["status"] == "provider_error"
    assert detail_legs[2]["switches"] == [{"from": "cheap-one", "to": "cheap-two"}]
    assert detail_legs[2]["checks"][0]["data"] == {"stalled": True, "minutes": 40}
    c8 = next(check for check in detail_legs[0]["checks"] if check["id"] == "C8")
    assert c8["data"] == {"ref": "facts.claims"}
    assert detail_legs[1]["helpers"] == []
    assert detail["series_report"]["totals"]["flags"] == []


def test_interim_deferred_final_and_lumped_publications_recover(tmp_path, monkeypatch, closed_series):
    store, runtime, marker = closed_series
    state = store.read()
    final = state["report"]
    started_before = len(runtime.started)
    # An interim audit_running report is a distinct immutable publication.
    state.update(audit={"verdict": "running"}, interim_return={
        "outcome": {"code": 0, "reason": "audit_running", "detail": "The clean series audit is running"},
        "report": None, "consumed": False})
    store.update(lambda current: current.update(audit=state["audit"], interim_return=state["interim_return"]))
    runtime.lose_capture_ack = True
    runtime.lose_capture_match = "📊 Series report"
    with pytest.raises(RuntimeError):
        R.write_report(store, runtime, state["interim_return"]["outcome"])
    interim = R.write_report(store, runtime, state["interim_return"]["outcome"])
    interim_summary = report_summary(runtime, interim)
    assert interim_summary["audit"]["verdict"] == "running"
    assert interim_summary["report"]["key"] != report_summary(runtime, final)["report"]["key"]
    # The lost summary acknowledgement recovered the same detail by digest key: one item, one summary.
    home = store.read()["records"]["evidence_home"]
    keys = [R.relay_identity(runtime.notes[child["uuid"]], "relay_record")["key"]
            for child in runtime.child_rows[home]]
    report_keys = [key for key in keys if key.startswith("report/")]
    assert len(report_keys) == 2  # the close's final report and the interim, distinct immutable payloads
    # An identical final payload recovers the identical capture, never a duplicate.
    store.update(lambda current: current.update(audit={"verdict": "none"}, interim_return=None))
    again = R.write_report(store, runtime, {"reason": "series_done",
                                            "detail": "The series reached its end", "code": 0})
    assert again == final
    keys = [R.relay_identity(runtime.notes[child["uuid"]], "relay_record")["key"]
            for child in runtime.child_rows[home]]
    assert [key for key in keys if key.startswith("report/")] == report_keys
    # The deferred supersession pointer is the one completion write.
    store.update(lambda current: current.update(
        deferred_audit={"report": final}, audit={"verdict": "GO"}))
    later = R.write_report(store, runtime, {"reason": "amended", "detail": "after remediation", "code": 3})
    R.complete_report_links(store, runtime, later)
    assert any(f"Superseded by {later}" in line for line in runtime.notes[final].splitlines())
    assert store.read()["deferred_audit"]["superseded_by"] == later
    # No seat was started by any report publication: the audit and wait counts are preserved.
    assert len(runtime.started) == started_before


def test_format_is_pinned_at_arming_and_legacy_pages_are_untouched(tmp_path, monkeypatch):
    work = git_repo(tmp_path)
    runtime = RecordingRuntime(worktree=work, tmp=tmp_path)
    # New compact and omitted arming pin 3; explicit legacy remains 1.
    def start_args(*flags):
        return R.parser().parse_args(["start", "--series", "[ap:SERIES]", "--program", "[ap:PROG]",
                                      "--agent", "cheap-one", "--round", "--worktree", str(work),
                                      "--scratch", str(tmp_path / "scratch"), *flags])
    assert R.validate_start(start_args("--records", "compact"), runtime)["record_format"] == 3
    assert R.validate_start(start_args(), runtime)["record_format"] == 3
    omitted = R.validate_start(start_args("--records", "legacy"), runtime)
    assert R.validate_start(start_args("--records", "legacy"), runtime)["record_format"] == 1
    # A state without the field is legacy, and resume never upgrades it.
    monkeypatch.setattr(R, "state_root", lambda: tmp_path / "relay-state")
    store = R.SeriesStore("[ap:SERIES]")
    armed = copy.deepcopy(omitted)
    armed.pop("record_format")
    with store.locked() as lock:
        store._save(lock, armed)
    R.resume(R.parser().parse_args(["resume", "--series", "[ap:SERIES]"]), runtime=runtime)
    assert "record_format" not in store.read()
    # Old pages are not rewritten by a compact close that lumps them in.
    old_note = "## Result\n" + fenced({"addendum": addendum(pieces_done=["P1"])})
    legacy_record = {"series": "[ap:OLD]", "program": "[ap:PROG]", "unit": "Unit", "n": 1,
                     "base": armed["base"], "head": armed["base"], "credited_head": armed["base"],
                     "standing_prompt": armed["standing_prompt"], "clause": "[ap:CLAUSE]",
                     "plan": plan(), "options": armed["options"], "cast": armed["cast"],
                     "done": ["P1", "P2", "P3"], "reopened": {}, "spills": {}, "pending": {},
                     "addenda": [], "flags": [], "reopen_orders": [], "ordered_hand_ups": [],
                     "acceptance_recordings": [], "acceptance_baselines": None,
                     "audit": {"verdict": "deferred"}, "prescreen": None, "lumped_records": [],
                     "legs": [{"leg": 1, "socket": "[ap:OLDLEG]", "header": header(), "session": "ses_old",
                               "phase": "processed", "agent": "cheap-one", "start": 1, "end": 2,
                               "checks": [], "addendum": addendum(pieces_done=["P1", "P2", "P3"]),
                               "facts": {"claims": [{"id": "P1.1", "run": "old", "exit": 0,
                                                     "stdout": "OLD-RAW-OUTPUT", "stderr": ""}],
                                         "sessions": [], "totals": {"calls": 1, "tokens": 2},
                                         "tests": [], "git": {"status": "available", "value": {
                                             "base": armed["base"], "head": armed["base"],
                                             "files": ["scripts/x.py"], "diff_stat": "x"}, "detail": ""}},
                               "evaluations": [{"number": 1, "written": True, "credited": True,
                                                "facts": {"claims": []}, "result": {"checks": []}}]}]}
    runtime.notes["[ap:OLDLEG]"] = old_note
    compact = R.validate_start(start_args("--records", "compact"), runtime)
    compact.update(lumped_records=[legacy_record], record_format=2)
    with store.locked() as lock:
        store._save(lock, compact)
    handle = R.write_report(store, runtime, {"reason": "series_done", "detail": "lumped close", "code": 0})
    summary = report_summary(runtime, handle)
    # One logical row per source leg, with the source series kept on combined rows.
    assert [row["leg"] for row in summary["legs"]] == [1, 1]
    assert summary["legs"][0]["series"] == "[ap:OLD]"
    # The predecessor's legacy evaluation is referenced, not duplicated or upgraded.
    pointer = summary["legs"][0]["evaluations"][0]
    assert pointer["evaluation"] == 1 and "evidence" not in pointer
    assert pointer["socket"] == "[ap:OLDLEG]" and pointer["written"] is True
    home = store.read()["records"]["evidence_home"]
    dock_keys = [R.relay_identity(runtime.notes[child["uuid"]], "relay_record")["key"]
                 for child in runtime.child_rows[home]]
    assert dock_keys and all(key.startswith("report/") for key in dock_keys)
    assert "OLD-RAW-OUTPUT" not in runtime.notes[handle]
    assert runtime.notes["[ap:OLDLEG]"] == old_note
    # Two compact records lump through the same one projection: nothing here
    # gates on formats matching, and no old page was rewritten.


def test_full_internal_results_still_decide_clean_credit_and_actions(tmp_path, monkeypatch):
    # The same owner run in both record formats: identical state outcomes,
    # credited done set, commands executed and seat starts — and a red claim
    # stops both formats alike: a summary never turns a failure into clean.
    def run_series(record_format, red):
        counter = tmp_path / f"counter-{record_format}-{red}"
        run = (f"printf x >> {counter}; false" if red else f"printf x >> {counter}")
        pieces = [piece("P1", done_when=[{"id": "P1.1", "kind": "test",
                                          "run": run, "expect": {"exit": 0}}]),
                  piece("P2"), piece("P3")]
        for item in pieces:
            item["tests"] = []
        root = tmp_path / f"series-{record_format}-{red}"
        root.mkdir()
        work = git_repo(root)
        runtime = RecordingRuntime(pieces, worktree=work, tmp=root)
        store = arm(root, monkeypatch, runtime, record_format=record_format, real_prescreen=True)
        code = R.owner(store, runtime=runtime)
        return code, store.read(), runtime, counter

    for red in (False, True):
        code1, state1, runtime1, counter1 = run_series(1, red)
        code2, state2, runtime2, counter2 = run_series(2, red)
        assert code1 == code2
        assert state1["done"] == state2["done"]
        assert state1["clean"] == state2["clean"]
        assert [leg["credited"] for leg in state1["legs"]] == [leg["credited"] for leg in state2["legs"]]
        assert len(runtime1.started) == len(runtime2.started)
        assert counter1.read_text() == counter2.read_text()
        if red:
            assert code1 == code2 == 3 and state1["clean"] is False and state1["done"] == []
        else:
            assert code1 == code2 == 0 and state1["clean"] is True
            assert state1["done"] == state2["done"] == ["P1", "P2", "P3"]


def test_packet_projection_keeps_check_lines_not_full_evidence(tmp_path, monkeypatch):
    work = git_repo(tmp_path)
    runtime = RecordingRuntime(worktree=work, tmp=tmp_path)
    store = arm(tmp_path, monkeypatch, runtime)
    leg = landed_leg(store)
    # Two similarly named piece ids, one red with long output; the exact
    # summary check/issue values and locators, never the raw claims body.
    claims = [{"id": "P1.1", "run": "printf green", "exit": 0, "stdout": "", "stderr": ""},
              {"id": "P11.1", "run": "printf red", "exit": 2, "stdout": LONG, "stderr": "note"}]
    items = [{"piece": "P1", "id": "P1.1", "kind": "test", "run": "printf green", "expect": {"exit": 0}},
             {"piece": "P11", "id": "P11.1", "kind": "test", "run": "printf red", "expect": {"exit": 0}}]
    checks = [{"id": "C8", "status": "back", "reason": "check_failed: claim",
               "detail": "P11.1 failed its expected result: printf red", "data": None}]
    payload, result = evaluation_payload(claims, items, checks)
    R.append_evaluation_facts(store, runtime, leg, payload, result)
    store.update(lambda current: current["legs"][0].setdefault(
        "evaluations", []).append(current["legs"][0]["evaluation_pending"]))

    selection = R.evaluation_check_selection(runtime, store.read(), store.read()["legs"][0], 1)
    assert selection["leg"] == 1 and selection["socket"] == "[ap:FIRSTL]"
    assert selection["base"] and selection["head"]
    assert selection["checks"] == [{"id": "C8", "status": "back", "reason": "check_failed: claim",
                                    "evidence": {"handle": selection["checks"][0]["evidence"]["handle"],
                                                 "section": "facts.checks", "key": "C8"}}]
    handle = selection["checks"][0]["evidence"]["handle"]
    assert R.relay_identity(runtime.notes[handle], "relay_record")["key"] == "evaluation/SERIES/1/1"
    assert [issue["id"] for issue in selection["issues"]] == ["P11.1"]
    issue = selection["issues"][0]
    assert issue["exit"] == 2 and issue["stdout_chars"] == len(LONG)
    assert issue["stdout_tail"] == LONG[-R.EXCERPT_CHARACTERS:]
    assert issue["evidence"] == {"handle": handle, "section": "facts.claims", "key": "P11.1"}
    assert selection["done_when"] == {"eligible": 2, "attempted": 2, "green": 1, "red": 1,
                                      "unknown": 0, "not_reached": 0}
    assert LONG not in json.dumps(selection)  # no raw claims body, only counts and the closing excerpt
    assert all(row["result"] in ("red", "unknown") for row in selection["issues"])
    # A legacy evaluation without a receipt answers with its leg handle and number.
    legacy_leg = {"leg": 9, "socket": "[ap:OLDLEG]", "evaluations": [{"number": 1}]}
    assert R.evaluation_check_selection(runtime, store.read(), legacy_leg, 1) == {
        "evaluation": 1, "leg": 9, "socket": "[ap:OLDLEG]", "status": "legacy"}
    with pytest.raises(R.FormError, match="no evaluation 2"):
        R.evaluation_check_selection(runtime, store.read(), store.read()["legs"][0], 2)
    # U2's selector (relay_piece_checks.py) has landed: the packet consumes this
    # projection, carrying the exact summary rows and the issue's closing
    # excerpt with its evidence locator, never the raw claims body.
    import relay_piece_checks
    armed = store.read()
    armed["piece_check"] = {"ruling": "[ap:DECISION]", "purpose": {"handle": "[ap:PROG]", "text": ""},
                            "sources": {"P1": {"paragraph": "Build P1.",
                                               "block": armed["plan"]["pieces"][0],
                                               "bindings": [], "contract": []}}}
    packet = relay_piece_checks.piece_check_packet(
        armed, {**store.read()["legs"][0], "check_selection": selection}, "P1", 1)
    assert "C8 · back · check_failed: claim" in packet["note"]
    assert "P11.1" in packet["note"] and "exit 2" in packet["note"]
    assert packet["pins"]["from"] == selection["base"] and packet["pins"]["to"] == selection["head"]
    assert LONG not in packet["note"]  # the issue's excerpt only, never the raw claims body


def test_piece_check_records_survive_compact_publication(tmp_path, monkeypatch, closed_series):
    """WO-1: the compact pages carry U2's piece-check record.

    A compact series with a retained application and repair publishes the
    piece-check rows — with their exact recorded fields and the application
    and check handles — on the open companion (each row with a locator into
    the open evidence), in the open evidence, and in the compact report
    summary before legs. The blind pages carry no piece-check row, field or
    handle. A series with neither state field publishes none of it.
    """
    import relay_piece_checks
    store, runtime, marker = closed_series
    state = store.read()
    # A series without delegation: no Piece checks section and no piece_checks key.
    closed_open = runtime.notes[state["prescreen_run"]["open_handle"]]
    closed_open_evidence = runtime.notes[state["prescreen_run"]["open_evidence"]["handle"]]
    closed_summary = report_summary(runtime, state["report"])
    assert "## Piece checks" not in closed_open and "piece_checks" not in closed_open
    assert "piece_checks" not in closed_open_evidence
    assert "piece_checks" not in closed_summary
    assert "piece_checks" not in report_detail(runtime, closed_summary)["series_report"]
    # The retained record: one applied check with its application, repair and attempt.
    record = {"id": "PC-SERIES-P1-1", "piece": "P1", "leg": 1, "evaluation": 1, "number": 1,
              "kind": "build", "phase": "applied", "action": "reopen",
              "application": "[ap:APPLICATION]", "socket": "[ap:CHECK]",
              "verdict": {"verdict": "repair: cheap", "reason": "A reproduced mismatch"},
              "attempts": [{"agent": "quick-sol61-max", "session": "ses_check", "status": "done",
                            "start": 1, "end": 2}]}
    store.update(lambda current: current.update(
        piece_check={"ruling": "[ap:DELEGATION]"}, piece_checks=[record]))
    state = store.read()
    expected = relay_piece_checks.piece_check_rows(state)
    assert expected["applications"][0]["socket"] == "[ap:APPLICATION]"
    assert expected["applications"][0]["check_socket"] == "[ap:CHECK]"
    assert expected["repairs"][0]["check"] == "[ap:CHECK]"
    screen = R.build_prescreen(state, runtime)
    report_handle = R.write_report(store, runtime, {"reason": "series_done",
                                                    "detail": "The piece-check fixture closed", "code": 0})
    summary = report_summary(runtime, report_handle)
    detail = report_detail(runtime, summary)
    # The compact report carries the same rows and handles before legs, in the detail too.
    assert summary["piece_checks"] == expected
    assert list(summary).index("piece_checks") < list(summary).index("legs")
    assert detail["series_report"]["piece_checks"] == expected
    # The open companion: a Piece checks section whose rows carry the exact
    # recorded fields and handles, each with a locator into the open evidence.
    open_note = runtime.notes[screen["open_handle"]]
    assert "## Piece checks" in open_note
    evidence_handle = screen["open_evidence"]["handle"]

    def located(row, key):
        return {**row, "evidence": {"handle": evidence_handle, "section": "piece_checks", "key": key}}

    rows = fence_value(open_note, "piece_checks")
    assert rows["applications"] == [located(expected["applications"][0],
                                            {"series": "[ap:SERIES]", "piece": "P1", "check": "PC-SERIES-P1-1"})]
    assert rows["repairs"] == [located(expected["repairs"][0],
                                       {"series": "[ap:SERIES]", "piece": "P1", "check": "[ap:CHECK]"})]
    assert rows["attempts"] == [located(expected["attempts"][0],
                                        {"series": "[ap:SERIES]", "piece": "P1", "check": "PC-SERIES-P1-1",
                                         "session": "ses_check"})]
    assert rows["unresolved"] == []
    # The open evidence contains the same complete piece_checks value.
    assert fence_value(runtime.notes[evidence_handle], "piece_checks") == expected
    # The blind summary and blind evidence contain no piece-check row, field or handle.
    blind = runtime.notes[screen["handle"]]
    blind_evidence = runtime.notes[screen["blind_evidence"]["handle"]]
    for note in (blind, blind_evidence):
        assert "## Piece checks" not in note and "piece_checks" not in note
        assert "[ap:APPLICATION]" not in note and "[ap:CHECK]" not in note
        assert "repair: cheap" not in note


def test_owner_records_credit_on_the_evaluation_pointer(tmp_path, monkeypatch, closed_series):
    """WO-2: every evaluation the owner credits reports `credited: true`.

    The retained `leg["evaluations"]` entry and the published evaluation
    pointers carry the credit on every path that credits — an ordinary
    continue, a BACK followed by the credited repair landing, a held stop with
    resume, and an owner re-entering a pending evaluation after a mid-landing
    death. A sent-back evaluation keeps `credited: false`.
    """
    # (i) An ordinary two-leg series: both landings credited, both pointers say so.
    store, runtime, marker = closed_series
    state = store.read()
    report = report_summary(runtime, state["report"])
    for leg, row in zip(state["legs"], report["legs"]):
        assert leg["credited"] is True
        assert leg["evaluations"][-1]["credited"] is True
        assert row["credited"] is True
        assert row["evaluations"][-1]["credited"] is True
        for pointer in row["evaluations"]:
            assert pointer["written"] is True and pointer["abandoned"] is False

    # (ii) A BACK and then a credited landing on one leg: only the credited
    # evaluation's pointer says credited; the sent-back one stays false.
    command = "printf 'receipt: would-be-fake.json\\n' >&2; test -f scripts/repaired.py"
    pieces = [piece("P1", done_when=[{"id": "P1.1", "kind": "test", "run": command,
                                      "expect": {"exit": 0}}]),
              piece("P2"), piece("P3")]
    back_root = tmp_path / "back"
    back_work = git_repo(back_root)
    back_runtime = RecordingRuntime(pieces, worktree=back_work, tmp=back_root)
    back_store = arm(back_root, monkeypatch, back_runtime, real_prescreen=True)
    assert R.owner(back_store, runtime=back_runtime) == 0
    back_state = back_store.read()
    first = back_state["legs"][0]
    assert first["credited"] is True and len(first["evaluations"]) == 2
    assert not first["evaluations"][0].get("credited")  # the sent-back evaluation
    assert first["evaluations"][1]["credited"] is True  # the credited repair landing
    back_report = report_summary(back_runtime, back_state["report"])
    assert back_report["legs"][0]["credited"] is True
    assert [pointer["credited"] for pointer in back_report["legs"][0]["evaluations"]] == [False, True]

    # (iii) A held stop, then a resume that continues the series: the held
    # landing's credit is on its evaluation pointer too.
    held_pieces = [piece("P1", check="after"), piece("P2", after=["P1"]), piece("P3")]
    held_root = tmp_path / "held"
    held_work = git_repo(held_root)
    held_runtime = RecordingRuntime(held_pieces, worktree=held_work, tmp=held_root)
    held_store = arm(held_root, monkeypatch, held_runtime, real_prescreen=True)
    assert R.owner(held_store, runtime=held_runtime) == 3  # the C14a held stop
    held_state = held_store.read()
    assert held_state["outcome"]["landing_stop"] == "held"
    assert held_state["legs"][0]["credited"] is True
    assert held_state["legs"][0]["evaluations"][-1]["credited"] is True
    held_report = report_summary(held_runtime, held_state["report"])
    assert held_report["legs"][0]["evaluations"][-1]["credited"] is True
    R.resume(R.parser().parse_args(["resume", "--series", "[ap:SERIES]", "--ruling", "[ap:DECISION]"]),
             runtime=held_runtime)
    assert R.owner(held_store, runtime=held_runtime) == 0
    resumed = held_store.read()
    resumed_report = report_summary(held_runtime, resumed["report"])
    for leg, row in zip(resumed["legs"], resumed_report["legs"]):
        assert leg["credited"] is True
        assert row["evaluations"][-1]["credited"] is True

    # (iv) An owner that re-enters a pending evaluation after a mid-landing
    # death: the credit lands on the retained entry as well.
    death_root = tmp_path / "reentry"
    death_work = git_repo(death_root)
    death_runtime = RecordingRuntime(worktree=death_work, tmp=death_root)
    death_store = arm(death_root, monkeypatch, death_runtime, real_prescreen=True)
    death_runtime.fail_append = True  # the owner dies after the evidence capture, before the summary
    assert R.owner(death_store, runtime=death_runtime) == 1  # the internal error finish
    assert not death_store.read()["legs"][0].get("evaluations")  # the history entry never landed
    assert R.owner(death_store, runtime=death_runtime) == 0   # the same owner re-enters
    recovered = death_store.read()
    assert recovered["legs"][0]["credited"] is True
    assert recovered["legs"][0]["evaluations"][-1]["credited"] is True
    recovered_report = report_summary(death_runtime, recovered["report"])
    assert recovered_report["legs"][0]["credited"] is True
    assert recovered_report["legs"][0]["evaluations"][-1]["credited"] is True
