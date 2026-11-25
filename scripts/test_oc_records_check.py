"""Fixture tests for oc.sh records_check: every YAML error in a program's records, with its line and exact repair."""
import asyncio
import json
import pytest

import oc_records_check as records

STATE = """⚙️ ConductorState

```yaml
conductor_state:
  version: 2333
  launch_c228: 'LAUNCHED 00:58Z; the reviewed prompt's explicit list'
  stage: implementation
  launch_c227: 'LAUNCHED 00:23Z; the author's second note'
  keep_writable: {written: '2026-11-22T13:22Z', nodes: ['[ap:AAAAAA] unit page']}
```
"""

QUICK = """⚡ Quick program.

```yaml
policy:
  profile: quick

quick_state:
  state: running
  record: "uploads AppData\\Local\\workflowy-mcp; worker (done\\) at 10:37"
```
"""


def test_every_apostrophe_error_is_listed_with_its_line_and_a_unique_repair():
    (result,) = records.check_note(STATE)
    errors = result["errors"]
    assert [e["line"] for e in errors] == [6, 8]
    assert all("apostrophe" in e["cause"] for e in errors)
    assert errors[0]["old"] in STATE and STATE.count(errors[0]["old"]) == 1
    assert "prompt''s" in errors[0]["new"] and "author''s" in errors[1]["new"]
    repaired = STATE.replace(errors[0]["old"], errors[0]["new"]).replace(errors[1]["old"], errors[1]["new"])
    assert records.check_note(repaired)[0]["errors"] == []


def test_invalid_escapes_in_double_quotes_get_their_backslashes_doubled():
    blocks = records.check_note(QUICK)
    assert [b["block"] for b in blocks] == ["policy, quick_state"]
    errors = blocks[0]["errors"]
    assert errors and errors[0]["line"] == 9 and "backslash" in errors[0]["cause"]
    repaired = QUICK
    for e in errors:
        repaired = repaired.replace(e["old"], e["new"])
    assert records.check_note(repaired)[0]["errors"] == []
    assert records.fix_escapes(r'a: "keep \n, \"quoted\" and \\ but fix \w"') == r'a: "keep \n, \"quoted\" and \\ but fix \\w"'


def test_an_unknown_problem_ends_the_list_and_says_run_again():
    note = "```yaml\nconductor_state:\n  a: [1, 2\n  b: 3\n```\n"
    (result,) = records.check_note(note)
    assert len(result["errors"]) == 1 and result["errors"][0]["old"] is None
    text, total = records.render("[ap:X]", "Program", [("ConductorState [ap:S]", [result])])
    assert total == 1 and "run this check again" in text


def test_summary_names_every_line_for_the_daily_hold():
    text = records.summary(records.check_note(STATE))
    assert "at note line 6" in text and "2 errors in all, at note lines 6, 8" in text
    assert records.summary(records.check_note("```yaml\na: 1\n```\n")) == ""


class FakeWorkflowy:
    def __init__(self, notes, rows):
        self.notes, self.rows = notes, rows

    async def read_note(self, handle):
        return f"name of {handle}", self.notes[handle]

    async def call(self, family, verb, params):
        assert (family, verb) == ("anchor", "dock.peek")
        return json.dumps({"success": True, "rows": self.rows})


def test_program_notes_read_the_root_and_its_live_conductor_state_only():
    wf = FakeWorkflowy({"[ap:PROG01]": QUICK, "[ap:STATE1]": STATE, "[ap:EXTRA1]": "no yaml"},
                       [{"ap_id": "[ap:STATE1]", "title": "⚙️ ConductorState · v2333"},
                        {"ap_id": "[ap:HIST01]", "title": "📜 ConductorState history · Program"},
                        {"ap_id": "[ap:CARD01]", "title": "📇 Card"}])
    name, notes, state = asyncio.run(records.program_notes(wf, "[ap:PROG01]", ["[ap:EXTRA1]"]))
    assert [handle for _, handle, _ in notes] == ["[ap:PROG01]", "[ap:STATE1]", "[ap:EXTRA1]"]
    assert state == (True, "state pointer: none; the one root child titled ⚙️ ConductorState · is [ap:STATE1]")
    checked = [(label, records.check_note(note)) for label, _, note in notes]
    text, total = records.render("[ap:PROG01]", name, checked)
    assert total == 3 and "✗ ConductorState [ap:STATE1]" in text and "· note [ap:EXTRA1]: no YAML block" in text


@pytest.mark.parametrize("pointer, ok, line", [
    ("[ap:STATE1]", True, "state pointer [ap:STATE1] → resolves to [ap:STATE1] ⚙️ ConductorState · v2333"),
    ("[ap:GONE01]", False, "state pointer [ap:GONE01]: the state pointer [ap:GONE01] resolves to no node of the program"),
])
def test_records_check_prints_the_state_pointer_and_whether_it_resolves(pointer, ok, line):
    """MasterSpec §9.2 and the backfill's §3.3 item 2: the pointer, whether it resolves, then whether the state parses."""
    root = f'```yaml\nprogram_interface:\n  state: "{pointer}"\n  schema_version: 1\n```\n'
    wf = FakeWorkflowy({"[ap:PROG01]": root, "[ap:STATE1]": STATE},
                       [{"ap_id": "[ap:STATE1]", "title": "⚙️ ConductorState · v2333"},
                        {"ap_id": "[ap:HIST01]", "title": "📜 ConductorState history · Program"}])
    name, notes, state = asyncio.run(records.program_notes(wf, "[ap:PROG01]"))
    assert state == (ok, line)
    assert [handle for _, handle, _ in notes] == (["[ap:PROG01]", "[ap:STATE1]"] if ok else ["[ap:PROG01]"])
    text, total = records.render("[ap:PROG01]", name, [(label, records.check_note(n)) for label, _, n in notes], state)
    assert (("· " if ok else "✗ ") + line) in text
    assert total >= (0 if ok else 1)
