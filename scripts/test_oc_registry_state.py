"""MasterSpec [ap:NMAS6N] §9.2 and C4: the state pointer, state_record and the pointer command (offline)."""
import asyncio
import json
from pathlib import Path

import pytest

import oc_archive_cut as A
import oc_archive_inventory as I
import oc_registry as R

ROOT_ID = "a0000000-0000-4000-8000-000000000000"
STATE_OK = "```yaml\nconductor_state:\n  version: 3\n  stage: implementation\n```"
STATE_BAD = "```yaml\nconductor_state:\n  version: 4\n  next_step: 'the unit's page'\n```"
POLICY = ("```yaml\npolicy:\n  profile: full\nquick_history:\n  - {at: '2026-11-20', note: kept}\n```\n")
INTERFACE = ("```yaml\nprogram_interface:\n  schema_version: 1\n  seeded_by: \"[ap:MGR001]\"\n  sessions:\n"
             "    - number: 1\n      state: stopped   # a comment that must survive\n  sessions_archive: null\n```\n")


def rows(*children, note=INTERFACE):
    root = {"id": ROOT_ID, "name": "[ap:PROG01] 🧊 PROGRAM · P #prog-root", "note": note, "parent_id": "vault"}
    return [I.inventory_row(root)] + [I.inventory_row({"id": i, "name": n, "note": t, "parent_id": ROOT_ID})
                                      for i, n, t in children]


LIVE = ("s1", "[ap:STATE1] ⚙️ ConductorState · v3 · implementation", STATE_OK)
HISTORY = ("h1", "[ap:HIST01] ⚙️ ConductorState history · P", STATE_OK)


def test_state_record_takes_the_one_titled_child_and_never_a_history_copy():
    got = R.state_record(rows(LIVE, HISTORY)[0], rows(LIVE, HISTORY))
    assert (got["node"]["id"], got["source"], got["error"], got["state"]["version"]) == ("s1", "title", None, 3)
    bare = ("s2", "ConductorState", STATE_OK)  # the emoji is optional
    assert R.state_record(rows(bare)[0], rows(bare))["node"]["id"] == "s2"
    assert R.state_record(rows(HISTORY)[0], rows(HISTORY)) == \
        {"node": None, "state": None, "pointer": None, "source": None, "error": None}


def test_a_state_that_does_not_parse_is_an_error_naming_it_and_nothing_falls_through():
    broken = ("s1", "[ap:STATE1] ⚙️ ConductorState · v4", STATE_BAD)
    got = R.state_record(rows(broken, HISTORY)[0], rows(broken, HISTORY))
    assert got["node"]["id"] == "s1" and got["state"] is None
    assert got["error"] == "the ConductorState [ap:STATE1] does not parse"


def test_two_titled_children_or_an_unresolved_pointer_is_an_error():
    second = ("s2", "[ap:STATE2] ⚙️ ConductorState · v1", STATE_OK)
    got = R.state_record(rows(LIVE, second)[0], rows(LIVE, second))
    assert got["node"] is None and got["error"] == "two root children are titled ⚙️ ConductorState ·: [ap:STATE1], [ap:STATE2]"
    pointed = INTERFACE.replace("  schema_version: 1\n", "  state: \"[ap:STATE2]\"\n  schema_version: 1\n")
    got = R.state_record(rows(LIVE, second, note=pointed)[0], rows(LIVE, second, note=pointed))
    assert (got["node"]["id"], got["source"], got["pointer"], got["error"]) == ("s2", "pointer", "[ap:STATE2]", None)
    gone = INTERFACE.replace("  schema_version: 1\n", "  state: \"[ap:GONE01]\"\n  schema_version: 1\n")
    got = R.state_record(rows(LIVE, note=gone)[0], rows(LIVE, note=gone))
    assert got["node"] is None and got["error"] == "the state pointer [ap:GONE01] resolves to no node of the program"


def test_the_pointer_edit_changes_one_line_and_nothing_else():
    note = POLICY + INTERFACE
    old, new = R._state_edit(note, "[ap:STATE1]")
    after = note.replace(old, new, 1)
    assert note.count(old) == 1 and after.count('state: "[ap:STATE1]"') == 1
    assert after.replace('  state: "[ap:STATE1]"\n', "", 1) == note
    assert R.live_registry(after)[0]["state"] == "[ap:STATE1]"
    assert R.sessions_block(after)[0] == R.sessions_block(note)[0]
    old2, new2 = R._state_edit(after, "[ap:STATE9]")
    assert after.replace(old2, new2, 1) == after.replace('"[ap:STATE1]"', '"[ap:STATE9]"', 1)


class Root:
    """The governed write path: one headings-only listing, root read and exact edit/readback."""

    def __init__(self, children, note=POLICY + INTERFACE, *, dock=False):
        self.children, self.note, self.calls = children, note, []
        self.name = "[ap:PROG01] P" + (" #wfy-ns" if dock else "")
        self.reads = []

    async def call(self, family, verb, params):
        self.calls.append((family, verb, params))
        if (family, verb) == ("glimpse", "run"):
            assert params == {"root_handle": "[ap:PROG01]", "recursive": False, "descend_policy": "all",
                              "allow_anchor_dock": True, "headings_only": True, "include_rows": True}
            return json.dumps({"rows": [{"uuid": ROOT_ID, "name": self.name, "depth": 0}] +
                                      [{"uuid": i, "name": n, "parent_id": ROOT_ID, "depth": 1}
                                       for i, n, _ in self.children]})
        if (family, verb) == ("node", "edit"):
            assert self.note.count(params["note_search"]) == 1
            self.note = self.note.replace(params["note_search"], params["note_replace"], 1)
            return json.dumps({"success": True})
        raise AssertionError((family, verb))

    async def read_note(self, handle):
        assert handle == "[ap:PROG01]"
        self.reads.append(handle)
        return "name", self.note


@pytest.mark.parametrize("dock", [False, True], ids=["plain root", "Dock root"])
def test_the_pointer_command_is_a_dry_run_until_apply_and_writes_only_the_pointer(dock):
    wf = Root([LIVE, HISTORY], dock=dock)
    before = wf.note
    shown = asyncio.run(R.state_pointer(wf, "[ap:PROG01]"))
    assert shown == {"program": "[ap:PROG01]", "target": "[ap:STATE1]", "before": None, "changed": True, "applied": False}
    assert wf.note == before and not [c for c in wf.calls if c[1] == "edit"]
    done = asyncio.run(R.state_pointer(wf, "[ap:PROG01]", target="[ap:STATE1]", apply=True))
    assert done["applied"] is True and wf.note.replace('  state: "[ap:STATE1]"\n', "", 1) == before
    again = asyncio.run(R.state_pointer(wf, "[ap:PROG01]", apply=True))
    assert again["changed"] is False and again["before"] == "[ap:STATE1]"
    assert len([c for c in wf.calls if c[:2] == ("glimpse", "run")]) == 3
    assert not [c for c in wf.calls if c[:2] == ("node", "scry")]
    assert all(handle == "[ap:PROG01]" for handle in wf.reads)


@pytest.mark.parametrize("children, target, refusal", [
    ([HISTORY], None, "refused: no direct root child is titled ⚙️ ConductorState ·"),
    ([LIVE, ("s2", "[ap:STATE2] ⚙️ ConductorState · v1", STATE_OK)], "[ap:STATE1]",
     "refused: two root children are titled ⚙️ ConductorState ·: [ap:STATE1], [ap:STATE2]"),
    ([LIVE, HISTORY], "[ap:HIST01]", "refused: [ap:HIST01] is not the direct root child titled ⚙️ ConductorState ·"),
])
def test_the_pointer_command_refuses_anything_but_the_one_titled_root_child(children, target, refusal):
    wf = Root(children)
    with pytest.raises(R.RegistryError) as caught:
        asyncio.run(R.state_pointer(wf, "[ap:PROG01]", target=target, apply=True))
    assert str(caught.value).startswith(refusal)
    assert not [c for c in wf.calls if c[1] == "edit"]


def test_the_launch_writer_never_raises():
    line = asyncio.run(R.write_state_pointer(Root([HISTORY]), "[ap:PROG01]"))
    assert line == "(no state pointer written: refused: no direct root child is titled ⚙️ ConductorState ·)"
    wf = Root([LIVE])
    assert asyncio.run(R.write_state_pointer(wf, "[ap:PROG01]")) == "✅ state pointer: [ap:STATE1]"
    assert asyncio.run(R.write_state_pointer(wf, "[ap:PROG01]")) == "✅ state pointer: [ap:STATE1] (unchanged)"


@pytest.mark.parametrize("children, target, refusal", [
    ([HISTORY], None, "refused: no direct root child is titled"),
    ([LIVE, ("s2", "[ap:STATE2] ⚙️ ConductorState · v1", STATE_OK)], None,
     "refused: two root children are titled"),
    ([LIVE, HISTORY], "[ap:HIST01]", "refused: [ap:HIST01] is not the direct root child"),
])
def test_bound_pointer_does_not_bypass_title_or_explicit_target_validation(children, target, refusal):
    note = (POLICY + INTERFACE).replace("  schema_version: 1\n", '  state: "[ap:STATE1]"\n  schema_version: 1\n')
    wf = Root(children, note=note)
    with pytest.raises(R.RegistryError, match=refusal.replace("[", r"\[").replace("]", r"\]")):
        asyncio.run(R.state_pointer(wf, "[ap:PROG01]", target=target, apply=True))
    assert wf.note == note
    assert len(wf.calls) == 1 and wf.calls[0][:2] == ("glimpse", "run")
    assert not wf.reads


@pytest.mark.parametrize("reply", [
    {"success": False, "error": "The root is unavailable."},
    {"rows": []},
    {"rows": [{"depth": 0, "name": "No root UUID"}]},
    {"rows": [{"depth": 0, "uuid": "one"}, {"depth": 0, "uuid": "two"}]},
])
def test_note_free_listing_failure_keeps_the_root_refusal_and_has_no_fallback(reply):
    wf = Root([LIVE])

    async def listing(family, verb, params):
        wf.calls.append((family, verb, params))
        assert (family, verb) == ("glimpse", "run")
        return json.dumps(reply)

    wf.call = listing
    with pytest.raises(R.RegistryError, match=r"refused: the root \[ap:PROG01\] could not be read:"):
        asyncio.run(R.state_pointer(wf, "[ap:PROG01]", apply=True))
    assert len(wf.calls) == 1 and not wf.reads


def test_demo2_slip_is_an_error_not_a_silent_read_of_the_history_copy():
    """C4's proof ([ap:5SWUPK]'s demo two): the live state has a stray apostrophe; the history copy decodes. Read on
    the snapshot path's own rows (the cut itself reads no state since C2, so it cannot slip either)."""
    snapshot = json.loads((Path(__file__).parent / "fixtures/safe_archiving/demo2.snapshot.json").read_text("utf-8"))
    inventory = I.inventory_from_snapshot(snapshot, "[ap:TESTBB]", I.DOCK_TAGS)
    got = R.state_record(inventory["root"], inventory["rows"])
    assert got["error"] == "the ConductorState [ap:STATEB] does not parse" and got["state"] is None
    assert got["node"]["name"] == "[ap:STATEB] ⚙️ ConductorState · v9 · implementation"
    output = A.plan_from_snapshot(snapshot, "[ap:TESTBB]", I.DOCK_TAGS)
    assert not any("conductor_state" in w for w in output["warnings"])  # the cut never read it
    moved = {i for e in output["program"] + output["working"] for i in e["member_ids"]}
    assert "bbbbbbbb-0000-4000-8000-000000000004" not in moved  # [ap:LIVEPG], the page the live note keeps
