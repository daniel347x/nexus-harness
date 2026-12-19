"""Kept pure-unit tests for oc_view_now (card rendering, window spans, balloon/handoff rounds,
activity timestamps, handoff_turn) and oc_view CLI routing / flag validation.

Pre-D2 oc_meta / engine.meta / test_engine_meta / oc_seal_ledger / N.DB / host_record /
agy_delivery_evidence tests are retired; Room-only NOW / running / Boom coverage lives in
test_oc_view_room_only.py, test_oc_running.py, test_no_cli_lock_or_poll_deadlines_9b.py, and
test_u9_c1b_boom_cut1_and_decoders.py.
"""
from __future__ import annotations

import io
import sys
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oc_view
import oc_view_now as N

NOW = 1_800_000_000_000
HOUR = 3_600_000


def card(result_state=None, owed=(), title="T"):
    c = {
        "title": title,
        "kind": "full",
        "purpose": {"at": 1_800_000_000, "by": "Manager-Session-442", "text": "Purpose text.", "rev": 1, "why": "initial"},
    }
    if result_state:
        c["result"] = {"at": 1_800_000_100, "by": "Conductor -001", "state": result_state, "text": "Result text."}
    c["owed"] = {"at": 1_800_000_100, "by": None, "items": list(owed)}
    return c


def assistant(created, text="", tool=None):
    content = ([{"type": "text", "text": text}] if text else [])
    if tool:
        content.append({"type": "tool", "name": tool, "state": {"status": "completed", "input": {"command": "ls"}}})
    return {"type": "assistant", "time": {"created": created}, "content": content}


@pytest.mark.parametrize("manager", [None, {"engine": "opencode"}, {"engine": "claude"}, {"engine": "antigravity"}])
def test_rewait_hint_supplies_the_required_wait_operand(manager):
    import re
    import shlex

    line = N.rewait_line("Still building", "oc.sh view --wait-on run00001", manager)
    command = re.search(r"`([^`]+)`", line).group(1)
    args = shlex.split(command)
    assert args == ["oc.sh", "view", "--wait-on", "run00001", "--wait", "3000"]
    assert "never resending the question" in line
    assert "background" in line


def test_now_and_find_wait_hints_preserve_run_ids_and_supply_the_wait_operand(monkeypatch):
    import re
    import shlex
    import oc_view_find
    import published_source

    monkeypatch.setattr(published_source, "stable_entry", lambda *args, **kwargs: Path("/owned/scripts/oc.sh"))
    lines = [
        N.wait_on_line([("[ap:FIRST]", "run00001"), ("[ap:SECOND]", "run00002")]),
        oc_view_find.wait_on_line({"runId": "find-000001"}),
    ]
    commands = [shlex.split(re.search(r"`([^`]+)`", line).group(1)) for line in lines]
    assert commands[0] == ["bash", "/owned/scripts/oc.sh", "view", "--wait-on", "run00001",
                           "--wait-on", "run00002", "--wait", "3000"]
    assert commands[1] == ["bash", "/owned/scripts/oc.sh", "view", "--wait-on", "find-000001",
                           "--wait", "3000"]


def test_stage_option_help_describes_agent_requests_not_fixed_overrides():
    import inspect

    source = inspect.getsource(oc_view.main)
    assert 'help="request answering agent (live stage choice)"' in source
    assert 'help="request gatherer agent (live stage choice)"' in source


def test_verbose_card_progress_is_printed_after_purpose():
    import program_cards

    current = card("halted")
    current["progress"] = {"text": "~40% · Leg 3 of 5", "at": 1_800_000_050, "by": "Conductor -001"}
    lines = N._card_lines(current)
    text = "\n".join(lines)
    assert text == program_cards.render_note(current)
    assert text.index("**Purpose**") < text.index("**Progress**") < text.index("**Result**")
    assert "**Progress** · " in text and "Conductor -001" in text and "~40% · Leg 3 of 5" in text


def test_verbose_card_prints_reports_between_result_and_owed():
    import program_cards

    current = card("done", owed=[TYPED_OWED])
    current["reports"] = {
        "at": 1_800_000_120,
        "by": "Conductor -001",
        "items": [
            {"id": "RPT002", "name": "The design", "address": "http://127.0.0.1:8505/r/RPT002/"},
            {"id": "RPT003", "name": "In progress", "since": "06:15"},
            {"earlier": 2},
        ],
    }
    text = "\n".join(N._card_lines(current))
    assert text == program_cards.render_note(current)
    assert text.index("**Result**") < text.index("**Reports**") < text.index("**Owed**")
    assert "- The design · [ap:RPT002] · http://127.0.0.1:8505/r/RPT002/" in text
    assert "- In progress · [ap:RPT003] · being written since 06:15" in text
    assert "- +2 earlier, tagged #prog-html under this program" in text
    assert "- Dan: Read the SkyView" in text


def test_window_spans():
    assert N.window_seconds("48h") == 172800 and N.window_seconds("2d") == 172800
    assert N.window_seconds("90m") == 5400 and N.window_seconds("6") == 21600
    with pytest.raises(ValueError):
        N.window_seconds("soon")


def test_verbose_lines_carry_the_newest_round_and_the_closing_turn_whole(monkeypatch):
    """A round's replies written beside tool calls come with its final reply, past the newest five or last three."""
    def round_of(start, label, steps):
        return ([{"type": "user", "time": {"created": start}, "text": "go"}]
                + [assistant(start + 1000 * (i + 1), f"{label} step {i}", tool="bash") for i in range(steps)]
                + [assistant(start + 1000 * (steps + 1), f"{label} final")])
    successor = NOW - HOUR
    histories = {"ses_new": round_of(successor - 200_000, "older", 2) + round_of(successor + 5000, "current", 7),
                 "ses_old": round_of(successor - 100_000, "earlier", 1) + round_of(successor - 50_000, "closing", 5)}

    def newest(sid, *, types=("assistant",), limit=N.SCAN):
        return [m for m in reversed(histories[sid]) if not types or m["type"] in types][:limit]
    monkeypatch.setattr(N, "newest_messages", newest)
    texts, tool = N.balloon("ses_new")
    assert [N.msg_text(m) for m in texts] == [f"current step {i}" for i in range(7)] + ["current final"]
    assert tool[0]["name"] == "bash"
    texts, final, wakes = N.handoff_texts("ses_old", successor)
    assert [N.msg_text(m) for m in texts] == [f"closing step {i}" for i in range(5)] + ["closing final"]
    assert (final, wakes) == ("closing final", 0)
    histories["ses_old"] = round_of(successor - 100_000, "earlier", 2) + round_of(successor - 50_000, "closing", 0)
    texts, _, _ = N.handoff_texts("ses_old", successor)  # a short closing turn still shows the last three
    assert [N.msg_text(m) for m in texts] == ["earlier step 1", "earlier final", "closing final"]


@pytest.mark.parametrize("argv,now", [([], True), (["--since", "6h"], True), (["-v"], True), (["[ap:AAAAAA]", "-v"], True),
                                      (["[ap:AAAAAA]", "-v", "--hint", "Question"], True), (["--hint", "Question"], True),
                                      (["[ap:AAAAAA]", "-v", "--hint", "Question", "--no-summary"], True),
                                      (["-v", "--hint", "Question", "--no-summary"], True),
                                      (["--records"], True), (["--running"], False), (["[ap:AAAAAA]"], False),
                                      (["--recent", "5"], False), (["--verify-programs"], False)])
def test_routing(monkeypatch, argv, now):
    calls = []

    async def fake_now(args):
        calls.append("now")
        return 0

    async def fake_run(args):
        calls.append("classic")
        return 0

    async def no_result_pages(handles, **kwargs):
        return []

    import oc_view_now
    monkeypatch.setattr(oc_view_now, "run_now", fake_now)
    monkeypatch.setattr(oc_view, "run", fake_run)
    monkeypatch.setattr(oc_view, "result_view_targets", no_result_pages)
    with pytest.raises(SystemExit):
        oc_view.main(argv)
    assert calls == (["now"] if now else ["classic"])


@pytest.mark.parametrize("argv", [["-v", "--hint", "Question"], ["-v", "--json", "--hint-file", "-"],
                                  ["[ap:AAAAAA]", "[ap:BBBBBB]", "-v", "--hint", "Question"],
                                  ["[ap:AAAAAA]", "[ap:BBBBBB]", "--tools", "--hint", "Question"]])
def test_a_question_goes_to_one_program_and_with_none_or_several_refuses_in_one_line(monkeypatch, capsys, argv):
    """A question targets one program (unless --programless is declared); with none or several, refuse in one line."""
    calls = []

    async def fake_now(args):
        calls.append(args)
        return 0
    monkeypatch.setattr(N, "run_now", fake_now)
    monkeypatch.setattr(sys, "stdin", io.StringIO("Question"))
    with pytest.raises(SystemExit) as raised:
        oc_view.main(argv)
    err = capsys.readouterr().err
    assert raised.value.code == 2 and not calls and err.count("error:") == 1
    assert err.strip().splitlines()[-1].endswith(
        "a question goes to one program: name it (or declare --programless)")


@pytest.mark.parametrize("argv", [["--recent", "5", "-v"], ["--running", "--since", "6h"], ["--full"], ["-v", "--detail"]])
def test_now_and_classic_flags_do_not_mix(argv, capsys):
    with pytest.raises(SystemExit) as raised:
        oc_view.main(argv)
    assert raised.value.code == 2


def test_activity_stamps_match_eastern_dst_midnight_and_cross_years():
    def ms(iso):
        return datetime.fromisoformat(iso).timestamp() * 1000
    summer = ms("2026-07-04T04:12:00+00:00")
    winter = ms("2027-01-04T05:31:00+00:00")
    assert N.activity_text(summer, winter, compact=True) == "2026-07-04 00:12 ET → 2027-01-04 00:31 ET"
    assert N.activity_text(None, winter, compact=True) == "? → 2027-01-04 00:31 ET"
    assert N.activity_text(summer, None) == "2026-07-04 00:12 ET → ?"
    assert N.activity_text(0, float("nan")) == "dates unknown"


def test_handoff_turn_distinguishes_typed_error_from_assistant_text_starting_with_unknown():
    import oc_view_reports as R
    msgs = [{"type": "assistant", "finish": "stop", "time": {"created": NOW - 10, "completed": NOW},
             "content": [{"type": "text", "text": "UNKNOWN: this is literal assistant prose"}]}]
    turn = R.handoff_turn(msgs, NOW)
    assert turn.error is None and turn.final == "UNKNOWN: this is literal assistant prose"
    turn_err = R.handoff_turn([], NOW)
    assert turn_err.error == "UNKNOWN: no turn evidence at successor creation" and turn_err.final is None


TYPED_OWED = {"owed_id": "o1", "action_kind": "review", "text": "Read the SkyView", "owners": ["dan"],
              "state": "open", "urgency": "batch", "version": 1}


def test_card_lines_print_typed_owed_items_without_internal_ids():
    current = card(
        "halted",
        owed=[
            TYPED_OWED,
            dict(TYPED_OWED, owed_id="o2", text="Merge", owners=["manager", "conductor"]),
            dict(TYPED_OWED, owed_id="o3", text="Withdrawn note", state="withdrawn"),
            dict(TYPED_OWED, owed_id="o4", text="Completed note", state="done"),
        ],
    )
    verbose = "\n".join(N._card_lines(current))
    compact = "\n".join(N._card_lines(current, compact=True))
    assert "- Dan: Read the SkyView\n- Manager + Conductor: Merge" in verbose
    assert "📇 Owed: Dan: Read the SkyView | Manager + Conductor: Merge" in compact
    assert "Withdrawn note" not in verbose + compact
    assert "Completed note" not in verbose + compact
    assert "owed_id" not in verbose + compact
