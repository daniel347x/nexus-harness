"""Fixture tests for oc.sh records_check: pure YAML syntax check over caller-named handles."""
from __future__ import annotations

import asyncio
import json
import re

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
    assert result["status"] == "does not parse"
    errors = result["errors"]
    assert [e["line"] for e in errors] == [6, 8]
    assert all("apostrophe" in e["cause"] for e in errors)
    assert errors[0]["old"] in STATE and STATE.count(errors[0]["old"]) == 1
    assert "prompt''s" in errors[0]["new"] and "author''s" in errors[1]["new"]
    repaired = STATE.replace(errors[0]["old"], errors[0]["new"]).replace(errors[1]["old"], errors[1]["new"])
    (repaired_result,) = records.check_note(repaired)
    assert repaired_result["status"] == "parses" and repaired_result["errors"] == []


def test_invalid_escapes_in_double_quotes_get_their_backslashes_doubled():
    blocks = records.check_note(QUICK)
    assert [b["block"] for b in blocks] == ["policy, quick_state"]
    assert blocks[0]["status"] == "does not parse"
    errors = blocks[0]["errors"]
    assert errors and errors[0]["line"] == 9 and "backslash" in errors[0]["cause"]
    repaired = QUICK
    for e in errors:
        repaired = repaired.replace(e["old"], e["new"])
    (repaired_result,) = records.check_note(repaired)
    assert repaired_result["status"] == "parses" and repaired_result["errors"] == []
    assert (
        records.fix_escapes(r'a: "keep \n, \"quoted\" and \\ but fix \w"')
        == r'a: "keep \n, \"quoted\" and \\ but fix \\w"'
    )


def test_an_unknown_problem_ends_the_list_and_says_run_again():
    note = "```yaml\nconductor_state:\n  a: [1, 2\n  b: 3\n```\n"
    (result,) = records.check_note(note)
    assert result["status"] == "does not parse"
    assert len(result["errors"]) == 1 and result["errors"][0]["old"] is None
    text, total = records.render([("[ap:STATE1]", "ConductorState", [result])])
    assert total == 1
    assert "✗ [ap:STATE1] (conductor_state): does not parse (1 error(s))" in text
    assert "run this check again" in text
    assert not re.search(r"\bvalid\b", text, re.I)


def test_summary_names_every_line_and_is_empty_when_parsing_or_absent():
    text = records.summary(records.check_note(STATE))
    assert "at note line 6" in text and "2 errors in all, at note lines 6, 8" in text
    assert records.summary(records.check_note("```yaml\na: 1\n```\n")) == ""
    assert records.summary(records.check_note("No fenced blocks here.")) == ""


def test_check_note_is_pure_syntax_only_never_semantic_or_interface_gated():
    # Absent block -> [] (block absent), never an error.
    assert records.check_note("No identity or fenced blocks.") == []

    # Syntactically clean policy/quick_state without program_interface -> parses cleanly.
    policy_only = "```yaml\npolicy:\n  profile: quick\nquick_state:\n  state: done\n```\n"
    (res_policy,) = records.check_note(policy_only)
    assert res_policy["status"] == "parses" and res_policy["errors"] == []

    # Syntactically clean program_pause with non-Dan fields / unknown keys -> parses cleanly (no semantic rules).
    non_dan_pause = (
        "```yaml\n"
        "program_pause:\n"
        "  by: Manager\n"
        "  via: email\n"
        "  extra_field: [1, 2, 3]\n"
        "```\n"
    )
    (res_pause,) = records.check_note(non_dan_pause)
    assert res_pause["status"] == "parses" and res_pause["errors"] == []

    # require_interface kwarg is deleted.
    with pytest.raises(TypeError):
        records.check_note("No blocks.", require_interface=True)


def test_unit7_oc_seal_status_call_shape_compatibility():
    """Preserves Unit 7's exact call shape at scripts/oc_seal_status.py:154-160."""
    absent = "Just prose."
    blocks_absent = records.check_note(absent, keys=["program_interface"])
    assert blocks_absent == [] and bool(blocks_absent) is False
    assert records.summary(blocks_absent) == ""

    non_mapping = "```yaml\nprogram_interface: 42\n```\n"
    blocks_ok = records.check_note(non_mapping, keys=["program_interface"])
    assert bool(blocks_ok) is True
    assert blocks_ok == [{"block": "program_interface", "status": "parses", "errors": []}]
    assert records.summary(blocks_ok) == ""

    broken = "```yaml\nprogram_interface: [unclosed\n```\n"
    blocks_bad = records.check_note(broken, keys=["program_interface"])
    assert blocks_bad[0]["status"] == "does not parse"
    problem = records.summary(blocks_bad)
    assert problem and "at note line" in problem

    keyed_quick = records.check_note(QUICK, keys=["policy", "quick_state"])
    assert keyed_quick[0]["status"] == "does not parse"
    assert "at note line 9" in records.summary(keyed_quick)


class FakeNamedWorkflowy:
    def __init__(self, notes: dict[str, str]):
        self.notes = dict(notes)
        self.read_handles: list[str] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def read_note(self, handle: str):
        self.read_handles.append(handle)
        if handle not in self.notes:
            raise KeyError(f"missing handle {handle}")
        return f"[name: not editable] Note {handle}", self.notes[handle]

    async def call(self, family: str, verb: str, params=None):
        raise AssertionError(f"unexpected Workflowy call: {family}.{verb}")


def test_read_named_notes_reads_in_caller_order_and_never_swallows():
    wf = FakeNamedWorkflowy({"[ap:A1]": "a", "[ap:B2]": "b"})
    rows = asyncio.run(records.read_named_notes(wf, ["[ap:A1]", "[ap:B2]"]))
    assert wf.read_handles == ["[ap:A1]", "[ap:B2]"]
    assert [(h, body) for h, _, body in rows] == [("[ap:A1]", "a"), ("[ap:B2]", "b")]

    with pytest.raises(records.NoteReadError) as exc:
        asyncio.run(records.read_named_notes(wf, ["[ap:A1]", "[ap:NOPE]"]))
    assert exc.value.handle == "[ap:NOPE]"
    assert isinstance(exc.value.cause, KeyError)


@pytest.mark.parametrize("as_json", [False, True])
def test_cli_outputs_parses_does_not_parse_and_block_absent(monkeypatch, capsys, as_json):
    import oc_view

    wf = FakeNamedWorkflowy({
        "[ap:OK01]": "```yaml\nalpha: 1\n```\n",
        "[ap:EMPTY1]": "Plain note without fences.\n",
        "[ap:BAD01]": STATE,
    })
    monkeypatch.setattr(oc_view, "Workflowy", lambda: wf)

    # Case 1: block absent only -> exit 0
    argv = ["[ap:EMPTY1]"] + (["--json"] if as_json else [])
    assert records.main(argv) == 0
    out = capsys.readouterr().out
    assert not re.search(r"\bvalid\b", out, re.I)
    if as_json:
        data = json.loads(out)
        assert data["handles"] == ["[ap:EMPTY1]"]
        assert data["status"] == "block absent"
        assert data["error_count"] == 0
        assert data["notes"] == [{"handle": "[ap:EMPTY1]", "name": "Note [ap:EMPTY1]",
                                  "status": "block absent", "blocks": []}]
    else:
        assert "records_check [ap:EMPTY1] · Note [ap:EMPTY1]" in out
        assert "· [ap:EMPTY1]: block absent" in out
        assert "No fenced YAML blocks found (block absent)." in out

    # Case 2: parses + duplicate handle deduplicated in caller order -> exit 0
    wf.read_handles.clear()
    argv = ["[ap:OK01]", "--note", "[ap:OK01]"] + (["--json"] if as_json else [])
    assert records.main(argv) == 0
    assert wf.read_handles == ["[ap:OK01]"]
    out = capsys.readouterr().out
    assert not re.search(r"\bvalid\b", out, re.I)
    if as_json:
        data = json.loads(out)
        assert data["status"] == "parses"
        assert data["error_count"] == 0
        assert data["notes"][0]["blocks"][0]["status"] == "parses"
    else:
        assert "✓ [ap:OK01] (alpha): parses" in out
        assert "All checked blocks parse." in out

    # Case 3: mix of parses, does not parse, block absent -> exit 1
    wf.read_handles.clear()
    argv = ["[ap:OK01]", "--note", "[ap:BAD01]", "--note", "[ap:EMPTY1]"] + (["--json"] if as_json else [])
    assert records.main(argv) == 1
    assert wf.read_handles == ["[ap:OK01]", "[ap:BAD01]", "[ap:EMPTY1]"]
    out = capsys.readouterr().out
    assert not re.search(r"\bvalid\b", out, re.I)
    if as_json:
        data = json.loads(out)
        assert data["status"] == "does not parse"
        assert data["error_count"] == 2
        assert [n["status"] for n in data["notes"]] == ["parses", "does not parse", "block absent"]
    else:
        assert "✓ [ap:OK01] (alpha): parses" in out
        assert "✗ [ap:BAD01] (conductor_state): does not parse (2 error(s))" in out
        assert "· [ap:EMPTY1]: block absent" in out
        assert "2 parse error(s)." in out


def test_cli_read_failure_exits_two_naming_failed_handle(monkeypatch, capsys):
    import oc_view

    wf = FakeNamedWorkflowy({"[ap:OK01]": "```yaml\na: 1\n```\n"})
    monkeypatch.setattr(oc_view, "Workflowy", lambda: wf)

    assert records.main(["[ap:GONE01]"]) == 2
    err1 = capsys.readouterr().err
    assert "[ap:GONE01]" in err1 and "KeyError" in err1

    assert records.main(["[ap:OK01]", "--note", "[ap:GONE02]"]) == 2
    err2 = capsys.readouterr().err
    assert "[ap:GONE02]" in err2 and "KeyError" in err2


def test_cli_rejects_deleted_mirror_flags_and_module_drops_deleted_symbols():
    for flag in ("--sync-mirrors", "--dry-run", "--force-overwrite-mirror"):
        with pytest.raises(SystemExit) as exc:
            records.main([flag, "[ap:PROG01]"])
        assert exc.value.code == 2

    deleted = (
        "MirrorDriftConflict",
        "sync_mirrors",
        "mirror_edit",
        "program_notes",
        "pause_errors",
        "pause_fields",
        "_pause_error",
        "_until_epoch",
        "_mirror_pause",
        "_mirror_policy",
        "_state_stage_configuration",
        "_sync_main",
        "_sync_error",
        "_write_note_edit",
        "_tool_error_text",
        "PAUSE_LINE",
        "PAUSE_TIME",
        "PAUSE_VIAS",
        "PAUSE_LIFT",
    )
    for name in deleted:
        assert not hasattr(records, name), f"deleted symbol {name!r} still present on oc_records_check"
