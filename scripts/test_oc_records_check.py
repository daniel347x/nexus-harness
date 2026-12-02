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


@pytest.mark.parametrize("note", ["No identity.", "```yaml\npolicy:\n  profile: quick\nquick_state:\n  state: done\n```"])
def test_a_missing_identity_is_missing_not_records_parse(note):
    checked = records.check_note(note, require_interface=True)
    text, total = records.render("[ap:PROG01]", "Scratch program", [("root note", checked)])
    assert total == 1 and "missing program_interface" in text and "Records parse." not in text
    assert records.check_note(note) == [] if note == "No identity." else not records.check_note(note)[0]["errors"]


def test_required_identity_accepts_legacy_minimum_and_does_not_duplicate_yaml_errors():
    assert not any(r["errors"] for r in records.check_note(
        "```yaml\nprogram_interface: {}\n```", require_interface=True))
    results = records.check_note("```yaml\nprogram_interface: [broken\n```", require_interface=True)
    assert sum(len(r["errors"]) for r in results) == 1


@pytest.mark.parametrize("as_json", [False, True])
def test_command_exits_one_for_a_missing_root_identity_in_text_and_json(monkeypatch, capsys, as_json):
    import oc_view

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            pass

    async def notes(*args):
        return "Scratch program", [("root note", "[ap:PROG01]", "No identity.")], (True, "state pointer: none")
    monkeypatch.setattr(oc_view, "Workflowy", Client)
    monkeypatch.setattr(records, "program_notes", notes)
    assert records.main(["[ap:PROG01]"] + (["--json"] if as_json else [])) == 1
    text = capsys.readouterr().out
    assert "missing program_interface" in text and "Records parse." not in text
    if as_json:
        assert json.loads(text)["notes"][0]["blocks"][0]["errors"][0]["line"] is None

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
