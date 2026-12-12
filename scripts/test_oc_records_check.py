"""Fixture tests for oc.sh records_check: every YAML error in a program's records, with its line and exact repair."""
import asyncio
import contextlib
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


# ----------------------------------------------------------------------------- the program_pause block (U03)

ROOT_NOTE = '```yaml\nprogram_interface:\n  schema_version: 1\n  seal: null\n```\n\n'
PAUSE = ('```yaml\nprogram_pause:\n  # Dan\'s acts only. Whether a pause is in force is Program Core\'s answer.\n'
         '  paused_at: "2026-12-05T14:02:11Z"\n  by: Dan\n  via: app:desktop\n  why: "coming back after the trial"\n'
         '  ref: "[ap:VTBBAP]"\n  unpaused_at: null\n  unpaused_by: null\n  unpaused_via: null\n```\n')
LIFTED = PAUSE.replace('  unpaused_at: null\n  unpaused_by: null\n  unpaused_via: null\n',
                       '  unpaused_at: "2026-12-06T09:15:00Z"\n  unpaused_by: Dan\n  unpaused_via: cli\n')


def pause_check(note):
    results = records.check_note(note, require_interface=True)
    return results, [e for r in results for e in r["errors"]]


def test_a_valid_pause_block_passes_paused_unpaused_or_as_oc_pause_writes_it():
    """Spec [ap:2UPBBM] §5.1: a block of Dan's acts, as written, parses and passes every rule of the record."""
    import oc_pause
    written = "```yaml\n" + oc_pause.render("PROG01", {
        "paused_at": "2026-12-05T14:02:11Z", "by": "Dan", "via": "cli", "why": None, "ref": None,
        "unpaused_at": None, "unpaused_by": None, "unpaused_via": None}) + "\n```\n"
    for block in (PAUSE, LIFTED, written, PAUSE.replace('"2026-12-05T14:02:11Z"', "2026-12-05T14:02:11Z")):
        results, errors = pause_check(ROOT_NOTE + block)
        assert errors == [], (block, errors)
        text, total = records.render("[ap:PROG01]", "Program", [("root note", results)])
        assert total == 0 and "✓ root note (program_pause): parses" in text and text.endswith("Records parse.")


@pytest.mark.parametrize("note, line, problem, fix", [
    (ROOT_NOTE + PAUSE + "\n" + PAUSE, 21, "a second program_pause block (2 in this note, at note lines 8, 21)",
     "keep the block of Dan's latest act and delete the other(s) whole"),
    (ROOT_NOTE + PAUSE.replace("  by: Dan\n", "  by: Manager\n"), 11, "by: Manager",
     "write by: Dan if Dan paused it; if he did not, delete the block whole"),
    (ROOT_NOTE + PAUSE.replace("  unpaused_at: null", '  unpaused_at: "2026-12-06T09:15:00Z"'), 15,
     "half an unpause: unpaused_at set, unpaused_by, unpaused_via null", "if Dan unpaused it, set all three"),
    (ROOT_NOTE + LIFTED.replace('"2026-12-06T09:15:00Z"', '"2026-12-04T09:15:00Z"'), 15,
     'unpaused_at "2026-12-04T09:15:00Z" is before paused_at "2026-12-05T14:02:11Z"',
     "correct unpaused_at (or paused_at) to the time Dan acted"),
], ids=["doubled", "wrong by", "half an unpause", "unpaused before paused"])
def test_a_malformed_pause_block_fails_with_its_line_and_its_fix_named(note, line, problem, fix):
    """§9 P2: a doubled block, a wrong by, a half-set unpause and an unpause before the pause each fail once, at their
    line, with the fix named; each is a block Program Core reads as unreadable (its status UNKNOWN)."""
    from engine.meta import rules
    results, errors = pause_check(note)
    assert [(e["line"], e["problem"]) for e in errors] == [(line, problem)]
    assert fix in errors[0]["fix"] and note.split("\n")[line - 1].strip()[:60] in errors[0]["text"]
    text, total = records.render("[ap:PROG01]", "Program", [("root note", results)])
    assert total == 1 and f"note line {line}: {problem}" in text and fix in text and "Records parse." not in text
    assert rules.pause_record(note).get("problem")
    assert records.summary(results).startswith(f"{problem} at note line {line}")


def test_the_record_holds_only_its_fields_each_in_its_form():
    """The strict rules beyond the four: no other key, a UTC time with Z, a door, one line of why, one quoted handle
    (an unquoted one gets its exact repair), a line outside every fence."""
    bad = (PAUSE.replace('  paused_at: "2026-12-05T14:02:11Z"', '  paused_at: "2026-12-05T14:02:11+01:00"')
           .replace("  via: app:desktop", "  via: email")
           .replace('  why: "coming back after the trial"', '  why: "line one\\nline two"')
           .replace('  ref: "[ap:VTBBAP]"', "  ref: [ap:VTBBAP]")
           .replace("  unpaused_via: null\n", "  unpaused_via: null\n  history: []\n"))
    note = ROOT_NOTE + bad
    _, errors = pause_check(note)
    assert [e["problem"].split(":")[0] for e in errors] == ["history", "paused_at", "via", "why", "ref"]
    ref = errors[-1]
    assert (ref["old"], ref["new"]) == ("  ref: [ap:VTBBAP]", '  ref: "[ap:VTBBAP]"') and note.count(ref["old"]) == 1
    assert "delete that line" in errors[0]["fix"] and "UTC, ISO 8601 with Z" in errors[1]["cause"]
    _, errors = pause_check(ROOT_NOTE + "program_pause: noted by hand\n\n" + PAUSE)
    assert [(e["line"], e["problem"]) for e in errors] == [
        (10, "a second program_pause block (2 in this note, at note lines 7, 10)"),
        (7, "a program_pause line outside a fenced yaml block")]
    _, errors = pause_check(ROOT_NOTE + PAUSE.replace("  via: app:desktop\n", ""))
    assert [e["problem"] for e in errors] == ["via: missing"]
    keyed = records.check_note(ROOT_NOTE + PAUSE.replace("  by: Dan\n", "  by: Manager\n"), keys=["program_pause"])
    assert [e["problem"] for e in keyed[0]["errors"]] == ["by: Manager"]


def test_a_root_without_a_pause_block_and_the_keyed_root_reads_are_unchanged():
    """Compatibility: no block, no pause rule; parse_root's keyed checks (program_interface, policy/quick_state) never
    read the pause block, so a bad one never changes a quick program's identity or done verdict."""
    assert pause_check(ROOT_NOTE)[1] == []
    bad = ROOT_NOTE + PAUSE.replace("  by: Dan\n", "  by: Manager\n")
    assert records.check_note(bad, keys=["program_interface"]) == [{"block": "program_interface", "errors": []}]
    assert records.check_note(bad, keys=["policy", "quick_state"]) == []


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


# ----------------------------------------------------------------------------- the guarded policy mirror (WO-8)

PROGRAM = "[ap:PROG01]"
POLICY_ROOT = """📇 Program interface

```yaml
program_interface:
  schema_version: 1
  state: "[ap:STATE1]"
```
"""
POLICY_STATE = """⚙️ ConductorState

```yaml
conductor_state:
  version: 7
  stage_configuration: "[ap:SC0001]"
```
"""
POLICY_STAGE = """🎛️ StageConfiguration

```yaml
stage_configuration:
  sensitivity_class: standard
  profile: full
```
"""


class MirrorWorkflowy:
    """The notes ``_mirror_policy`` reads, plus every exact-text edit it writes."""

    def __init__(self, notes):
        self.notes = dict(notes)
        self.edits = []

    async def read_note(self, handle):
        return f"name of {handle}", self.notes[handle]

    async def children(self, handle):
        raise AssertionError("a pinned state pointer never lists the root's children")

    async def call(self, family, verb, params):
        assert (family, verb) == ("node", "edit"), (family, verb)
        node = params["node_handle"]
        old, new = params["note_search"], params["note_replace"]
        assert self.notes[node].count(old) == 1, (node, old)
        self.notes[node] = self.notes[node].replace(old, new, 1)
        self.edits.append(params)
        return json.dumps({"success": True})


def policy_workflowy():
    return MirrorWorkflowy({PROGRAM: POLICY_ROOT, "[ap:STATE1]": POLICY_STATE, "[ap:SC0001]": POLICY_STAGE})


@contextlib.contextmanager
def policy_store(digest=None):
    """The one engine store past the cutover, holding the program_config whose mirror digest is ``digest``."""
    from engine.prog.store import ProgRecords, policy_source_sha256
    from engine.store import Store

    store = Store.open()
    try:
        ProgRecords.ensure(store)
        owner = ProgRecords(store, clock=lambda: 1000.0)
        owner.mark_migrated(at=900.0)
        owner.mark_engine_typed_migrated(at=900.0)
        owner.mark_engine_typed_verified(at=900.0)
        if digest is None:
            digest = policy_source_sha256(POLICY_ROOT, POLICY_STATE, "[ap:SC0001]", POLICY_STAGE)
        owner.set_program_config(PROGRAM, kind="full", stage_config_handle="[ap:SC0001]",
                                 policy_source="stage_config", policy={"profile": "full"},
                                 mirror_sha256=digest)
        yield store
    finally:
        store.close()


async def run_mirror(store, wf, *, dry_run=False, force=False):
    from engine.prog.store import ProgRecords

    cfg = ProgRecords.program_config(store, PROGRAM)
    return await records._mirror_policy(store, wf, ProgRecords(store), PROGRAM, wf.notes[PROGRAM], cfg, dry_run, force)


@pytest.mark.parametrize("dry_run", [True, False])
def test_an_in_sync_full_program_is_in_sync_with_zero_writes(dry_run):
    """WO-8 (`[ap:HRHQU6]`): the pointer AND the live StageConfiguration's note both make the digest, so a healthy
    program that already matches its recorded mirror digest answers in_sync — never a false MirrorDriftConflict — and
    writes nothing."""
    wf = policy_workflowy()
    with policy_store() as store:
        assert asyncio.run(run_mirror(store, wf, dry_run=dry_run)) == "in_sync"
        assert wf.edits == []


def test_a_live_stage_configuration_edited_under_the_same_pointer_still_conflicts():
    """A pointer that has not moved is not proof: the selected note's own text is in the digest, so a hand edit of the
    same-pointed StageConfiguration is genuine drift and refuses with zero writes when force=False."""
    wf = policy_workflowy()
    wf.notes["[ap:SC0001]"] = POLICY_STAGE.replace("standard", "company_restricted")
    with policy_store() as store:
        with pytest.raises(records.MirrorDriftConflict):
            asyncio.run(run_mirror(store, wf))
        assert wf.edits == []


def test_a_moved_pointer_is_drift_and_force_overwrites_it_exactly_once():
    """The ConductorState's stage_configuration moved: drift when force is False; --force-overwrite-mirror writes the
    recorded handle back in one exact edit, after which the same call reads in_sync with no second write."""
    wf = policy_workflowy()
    wf.notes["[ap:STATE1]"] = POLICY_STATE.replace("[ap:SC0001]", "[ap:SC0002]")
    wf.notes["[ap:SC0002]"] = POLICY_STAGE
    with policy_store() as store:
        with pytest.raises(records.MirrorDriftConflict):
            asyncio.run(run_mirror(store, wf))
        assert wf.edits == []
        assert asyncio.run(run_mirror(store, wf, force=True)) == "written"
        assert len(wf.edits) == 1 and 'stage_configuration: "[ap:SC0001]"' in wf.notes["[ap:STATE1]"]
        assert asyncio.run(run_mirror(store, wf)) == "in_sync" and len(wf.edits) == 1


def test_sync_mirrors_propagates_the_conflict_and_the_command_exits_six(monkeypatch, capsys):
    """The command's own contract: `--sync-mirrors` turns the same refusal into exit 6, with zero Workflowy writes."""
    import oc_common

    wf = policy_workflowy()
    wf.notes["[ap:SC0001]"] = POLICY_STAGE.replace("standard", "company_restricted")
    with policy_store() as store:
        with pytest.raises(records.MirrorDriftConflict):
            asyncio.run(records.sync_mirrors(store, wf, program=PROGRAM))

    class Client:
        async def __aenter__(self):
            return wf

        async def __aexit__(self, *exc):
            return False
    monkeypatch.setattr(oc_common, "Workflowy", Client)
    assert records.main(["--sync-mirrors", PROGRAM, "--json"]) == 6
    answer = json.loads(capsys.readouterr().out)
    assert answer["ok"] is False and answer["error"] == "mirror_drift" and wf.edits == []
