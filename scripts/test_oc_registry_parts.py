"""MasterSpec §9.1: the Conductor sessions archive written in parts, read as one archive.

The writer closes a part when a write would take it past PART_BYTES: the next part names every earlier part, the
root's pointer moves to it, and the closed part is frozen and never written again (a daemon without node.freeze
closes it anyway and says so). Every reader follows the parts in order, so the rows, the numbering, the newest
Briefs and the cut's Dock number read exactly as from one archive. A part a cut has taken out of Workflowy is read
by handle; a part that cannot be read is a named problem, never an empty part (A-3). Every part stays a control
record (§5.2). No live Workflowy, daemon or model call is made.
"""
import asyncio
import copy
import json
from unittest.mock import patch

import pytest
import yaml

import oc_freeze
import oc_registry as registry
import oc_view
import oc_view_story as story
from oc_launch import compose_row

PROGRAM = "[ap:PROG01]"
P1, P2, P3 = "[ap:ARCH01]", "[ap:ARCH02]", "[ap:ARCH03]"


@pytest.fixture(autouse=True)
def clear_cache():
    registry._cache.clear()
    yield
    registry._cache.clear()


# --------------------------------------------------------------------------- the same history, one archive or three parts

def conductor(number, *, report=None):
    return {"number": number, "opencode_session_id": f"ses_{number}", "entry_action": "resume",
            "human_present": False, "authority": "[ap:AUTH01]", "state": "stopped",
            "report": report or f"[ap:RP{number:04d}]", "briefs": [f"[ap:BR{number:04d}]"]}


def part_note(rows, place=1, earlier=()):
    value = {"schema_version": 1 if place == 1 else 2, "program": PROGRAM}
    if place > 1:
        value.update({"part": place, "earlier": list(earlier)})
    value["sessions"] = copy.deepcopy(list(rows))
    return yaml.safe_dump({registry.ARCHIVE_KEY: value}, sort_keys=False, allow_unicode=True)


def yaml_root(live=(), *, pointer=P3, version=4):
    interface = {"schema_version": 1, "seeded_by": "human", "seal": None, "sessions": copy.deepcopy(list(live)),
                 "sessions_archive": pointer, "sessions_archive_version": version}
    return ("Root prose stays whole.\n```yaml\n" + yaml.safe_dump({"program_interface": interface}, sort_keys=False)
            + "```\nOther prose.\n")


def layouts():
    """(one archive's note, [three parts' notes]): the same history. Session -003 closed late, so its row sits in
    the newest part; session -007 was closed again with a new report after its first copy's part had closed."""
    history = [conductor(n, report="[ap:RPNEW7]" if n == 7 else None) for n in range(1, 41)]
    one = part_note(history)
    first = part_note([conductor(n) for n in range(1, 16) if n != 3])
    second = part_note([conductor(n) for n in range(16, 31)], 2, [P1])
    third = part_note([conductor(3), conductor(7, report="[ap:RPNEW7]"), *[conductor(n) for n in range(31, 41)]],
                      3, [P1, P2])
    return one, [first, second, third]


def inventory_row(number, name, ap, note, parent="root"):
    return {"uuid": f"{number:08x}-1111-2222-3333-444444444444", "parent_id": parent, "name": f"{ap} {name}",
            "ap_id": ap, "tags": [], "self_bytes": len(note), "created_at": 1, "modified_at": 1, "note": note}


def inventories(one, parts):
    whole = [inventory_row(3, registry.ARCHIVE_TITLE, P3, one)]
    split = [inventory_row(1, registry.ARCHIVE_TITLE, P1, parts[0]),
             inventory_row(2, registry.ARCHIVE_TITLE + " · part 2", P2, parts[1]),
             inventory_row(3, registry.ARCHIVE_TITLE + " · part 3", P3, parts[2])]
    return whole, split


# --------------------------------------------------------------------------- a fake Workflowy that holds parts

class PartsWorkflowy:
    """Notes by handle, a root's children, captures, edits, appends and node.freeze; a frozen node refuses writes
    as the daemon does (§4.3), so a write to a closed part fails the test."""

    def __init__(self, notes, *, names=None, freeze="ok"):
        self.notes = dict(notes)
        self.names = dict(names or {})
        self.parents = {handle: PROGRAM for handle in self.notes if handle != PROGRAM}
        self.frozen, self.writes, self.reads, self.freezes = set(), [], [], []
        self.freeze = freeze
        self.gone = set()
        self.fail_before = None  # (verb, handle, text in the new value): raise before applying, once

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def read_note(self, handle):
        self.reads.append(handle)
        if handle in self.gone:
            raise RuntimeError(f"{handle} is unreadable")
        return self.names.get(handle, handle), self.notes[handle]

    async def children(self, handle):
        return [{"uuid": child, "name": self.names.get(child, "")} for child, parent in self.parents.items()
                if parent == handle]

    async def call(self, family, verb, params):
        self.writes.append((family, verb, copy.deepcopy(params)))
        handle = params.get("node_handle")
        if self.fail_before and self.fail_before[0] == verb and self.fail_before[1] == handle and \
                self.fail_before[2] in (params.get("note_replace") or ""):
            self.fail_before = None
            raise OSError("the connection dropped before the write")
        if verb in ("edit", "append_note") and handle in self.frozen:
            return json.dumps({"success": False, "error": {"code": "frozen_target", "message": f"{handle} is frozen"}})
        if verb == "point.capture":
            assert params["record_kind"] == "log" and params["ap_id"] == "auto"
            new = f"[ap:ARCH{len([h for h in self.notes if h.startswith('[ap:ARCH')]) + 1:02d}]"
            assert new not in self.notes and family == "anchor" and not params.get("tags")
            self.notes[new], self.names[new] = params["content"], f"{new} {params['name']}"
            self.parents[new] = params["parent_handle"]
            return json.dumps({"success": True, "detail": {"ap_id": new}})
        if verb == "edit":
            before = self.notes[handle]
            assert before.count(params["note_search"]) == 1
            self.notes[handle] = before.replace(params["note_search"], params["note_replace"], 1)
            return json.dumps({"success": True})
        if verb == "append_note":
            self.notes[handle] += params.get("separator", "\n") + params["text"]
            return json.dumps({"success": True})
        if verb == "freeze":
            self.freezes.append(copy.deepcopy(params))
            if self.freeze == "unknown":
                return json.dumps({"success": False, "operation": None,
                                   "error": {"code": oc_freeze.UNKNOWN_VERB, "message": "unknown operation node.freeze"}})
            self.frozen.update(params["handles"])
            return json.dumps({"success": True, "detail": {"frozen": params["handles"], "refused": []}})
        raise AssertionError((family, verb))

    def writes_to(self, handle):
        return [w for w in self.writes if w[1] in ("edit", "append_note") and w[2].get("node_handle") == handle]


def raw_root(rows, *, authority="[ap:AUTH01]", pointer=None, version=1):
    body = "".join(compose_row(number, "resume", False, authority, ["[ap:BRIEF1]"], "    ")
                   .replace("state: registered", f"state: {state}") for number, state in rows)
    return ("Prose stays whole.\n```yaml\nprogram_interface:\n  schema_version: 1\n  seal: null\n"
            + ("  sessions:\n" + body if body else "  sessions: []\n")
            + (f'  sessions_archive: "{pointer}"\n  sessions_archive_version: {version}\n' if pointer else "")
            + "```\nOther prose.\n")


BIG = "x" * 3000  # a row of about 3.3 KB: thirty of them pass one part


def numbers(rows):
    return [int(row["number"]) for row in rows]


# --------------------------------------------------------------------------- an archive split into parts reads equal

def test_an_archive_split_into_parts_reads_exactly_as_one_archive():
    one, parts = layouts()
    note = yaml_root()  # every root row closed: the newest Briefs and the Dock number come from the archive alone
    whole, split = inventories(one, parts)
    interface = registry.live_registry(note)[0]
    # The rows: the pure reader, the inventory reader, and the shared reader by handle.
    expected = registry.merged_registry(note, one)
    assert registry.merged_registry(note, parts) == expected
    assert numbers(expected[1]) == list(range(1, 41)) and expected[1][6]["report"] == "[ap:RPNEW7]"
    assert registry.registry_in_inventory(interface, split) == registry.registry_in_inventory(interface, whole) \
        == expected[0]
    by_handle = PartsWorkflowy({PROGRAM: note, P1: parts[0], P2: parts[1], P3: parts[2]})
    assert asyncio.run(registry.read_registry(by_handle, note)) == expected
    assert by_handle.reads == [P3, P1, P2]
    from_inventory = PartsWorkflowy({PROGRAM: note})
    assert asyncio.run(registry.read_registry(from_inventory, note, inventory=split)) == expected
    assert from_inventory.reads == []  # every part came with the caller's own inventory
    # The newest Briefs (the records line), from the merged registry and from the cache-only probe.
    assert oc_view.program_records(note, interface=registry.merged_registry(note, parts)[0]) == \
        oc_view.program_records(note, interface=expected[0])
    assert "Briefs [ap:BR0040]" in oc_view.program_records(note, interface=expected[0])
    lines = []
    for notes in ({PROGRAM: note, P3: one}, {PROGRAM: note, P1: parts[0], P2: parts[1], P3: parts[2]}):
        registry._cache.clear()
        with patch.object(oc_view, "Workflowy", return_value=CacheWF(notes)):
            lines.append(asyncio.run(oc_view.read_program_records([PROGRAM])))
    assert lines[0] == lines[1] and lines[1][1] == [] and "Briefs [ap:BR0040]" in lines[1][0][PROGRAM]
    # The cut's Dock number and the registry it carries.
    import oc_archive_cut as cut
    from test_oc_archive_frozen import ripe_facts
    plans = [cut.plan_cut({"uuid": "root"}, rows, ripe_facts([]), interface=interface) for rows in (whole, split)]
    assert plans[0]["number"] == plans[1]["number"] == 40
    assert plans[0]["registry"] == plans[1]["registry"] == expected[1]
    # The story's registry; no part is ever a story working note.
    root_row = {"id": "root", "parent_id": None, "name": "[ap:PROG01] Program", "note": note}
    stories = [asyncio.run(story._full_registry(PartsWorkflowy({}), [root_row, *rows])) for rows in (whole, split)]
    assert stories[0] == stories[1] == expected
    assert all(story._registry_fixture(row) for row in split)
    # The numbering: the next session is the highest over every part, plus one.
    allocated = []
    for notes in ({PROGRAM: note, P3: one}, {PROGRAM: note, P1: parts[0], P2: parts[1], P3: parts[2]}):
        registry._cache.clear()
        allocated.append(asyncio.run(registry.register(PartsWorkflowy(notes), PROGRAM, authority="Dan",
                                                       session_id="ses_next"))["number"])
    assert allocated == [41, 41]


class CacheWF:
    """The --records probe's cache-only scry (oc_common.cached_note), one node per handle."""

    def __init__(self, notes):
        self.notes = notes

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def call(self, family, verb, params):
        handle = params["root_handle"]
        return json.dumps({"root": {"id": "00000001-1111-4111-8111-111111111111", "name": handle,
                                    "note": self.notes[handle]}})


# --------------------------------------------------------------------------- the writer

def test_the_writer_closes_a_part_at_its_size_freezes_it_and_never_writes_it_again():
    rows = [(number, "stopped") for number in range(1, 31)]
    note = raw_root(rows, authority=BIG)
    wf = PartsWorkflowy({PROGRAM: note})
    before = registry.live_registry(note)[1]
    result = asyncio.run(registry.move_closed_rows(wf, PROGRAM))
    assert result["moved"] == list(range(1, 31)) and result["archive"] == P2 and result["rows"] == 30
    assert result["closed"] == [{"part": P1, "next": P2, "frozen": True, "note": None}]
    first, second = registry.archive_record(wf.notes[P1]), registry.archive_record(wf.notes[P2])
    assert len(wf.notes[P1].encode()) <= registry.PART_BYTES and first["part"] == 1 and first["sessions"]
    assert second["part"] == 2 and second["earlier"] == [P1] and second["program"] == PROGRAM
    assert numbers(first["sessions"]) + numbers(second["sessions"]) == list(range(1, 31))
    assert wf.names[P2].endswith(registry.ARCHIVE_TITLE + " · part 2")
    interface = registry.live_registry(wf.notes[PROGRAM])[0]
    assert interface[registry.POINTER] == P2 and interface["sessions"] == []
    assert wf.freezes == [{"handles": [P1], "basis": "write_once", "basis_ref": P2, "by": "oc.sh registry"}]
    assert asyncio.run(registry.read_registry(wf, wf.notes[PROGRAM], cache=False))[1] == before
    # A closed part is never written again: a session closed again, whose copy is in the closed part, goes to the
    # open part, and the newer copy is what every reader sees. A reattach reads it from there too.
    frozen_note, writes = wf.notes[P1], len(wf.writes_to(P1))
    result = asyncio.run(registry.move_closed_rows(wf, PROGRAM, close_numbers=[2], report="[ap:REPORT2]"))
    assert result["moved"] == [2] and "closed" not in result
    assert wf.notes[P1] == frozen_note and len(wf.writes_to(P1)) == writes
    assert 2 in numbers(registry.archive_record(wf.notes[P2])["sessions"])
    rows_after = asyncio.run(registry.read_registry(wf, wf.notes[PROGRAM], cache=False))[1]
    assert numbers(rows_after) == list(range(1, 31)) and rows_after[1]["report"] == "[ap:REPORT2]"
    asyncio.run(registry.activate(wf, PROGRAM, 5))
    assert [(row["number"], row["state"]) for row in registry.live_registry(wf.notes[PROGRAM])[1]] == [(5, "running")]
    assert wf.notes[P1] == frozen_note


def test_a_daemon_without_node_freeze_closes_the_part_anyway_and_says_so(capsys):
    wf = PartsWorkflowy({PROGRAM: raw_root([(number, "stopped") for number in range(1, 31)], authority=BIG)},
                        freeze="unknown")
    result = asyncio.run(registry.move_closed_rows(wf, PROGRAM))
    closed, = result["closed"]
    assert closed["part"] == P1 and closed["next"] == P2 and closed["frozen"] is False
    assert closed["note"] == "(not frozen: the daemon has no node.freeze yet)"
    err = capsys.readouterr().err.strip().splitlines()
    assert len(err) == 1 and P1 in err[0] and "the daemon has no node.freeze yet" in err[0]
    assert registry.live_registry(wf.notes[PROGRAM])[0][registry.POINTER] == P2
    frozen_note = wf.notes[P1]
    asyncio.run(registry.move_closed_rows(wf, PROGRAM, close_numbers=[3], report="[ap:REPORT3]"))
    assert wf.notes[P1] == frozen_note  # closed, though not frozen: never written again


def test_an_interrupted_start_adopts_the_part_it_already_created():
    rows = [(number, "stopped") for number in range(1, 31)]
    wf = PartsWorkflowy({PROGRAM: raw_root(rows, authority=BIG)})
    before = registry.live_registry(wf.notes[PROGRAM])[1]
    wf.fail_before = ("edit", PROGRAM, f'sessions_archive: "{P2}"')  # the root's pointer never moved to part 2
    with pytest.raises(OSError):
        asyncio.run(registry.move_closed_rows(wf, PROGRAM))
    assert registry.live_registry(wf.notes[PROGRAM])[1] == before  # no source row was removed
    assert registry.live_registry(wf.notes[PROGRAM])[0][registry.POINTER] == P1 and not wf.freezes
    result = asyncio.run(registry.move_closed_rows(wf, PROGRAM))
    assert result["archive"] == P2 and result["closed"][0]["part"] == P1
    assert len([w for w in wf.writes if w[1] == "point.capture"]) == 2  # part 1 once, part 2 once
    assert asyncio.run(registry.read_registry(wf, wf.notes[PROGRAM], cache=False))[1] == before


def test_an_existing_oversized_archive_is_closed_whole_at_its_next_write():
    legacy = (registry.ARCHIVE_KEY + ':\n  schema_version: 1\n  program: "[ap:PROG01]"\n  sessions:\n'
              + "".join(compose_row(n, "resume", False, BIG, ["[ap:BRIEF1]"], "    ")
                        .replace("state: registered", "state: stopped") for n in range(1, 26)))
    assert len(legacy.encode()) > registry.PART_BYTES
    wf = PartsWorkflowy({PROGRAM: raw_root([(26, "stopped"), (27, "running")], pointer=P1), P1: legacy})
    result = asyncio.run(registry.move_closed_rows(wf, PROGRAM))
    assert result["moved"] == [26] and result["archive"] == P2 and result["closed"][0]["part"] == P1
    assert wf.notes[P1] == legacy and not wf.writes_to(P1)  # nothing split, rewritten or migrated
    assert numbers(registry.archive_record(wf.notes[P2])["sessions"]) == [26]
    assert numbers(asyncio.run(registry.read_registry(wf, wf.notes[PROGRAM], cache=False))[1]) == list(range(1, 28))


# --------------------------------------------------------------------------- parts that left, parts that cannot be read

def test_a_part_that_left_workflowy_is_read_by_handle_and_one_that_cannot_be_read_is_named():
    one, parts = layouts()
    note = yaml_root()
    interface = registry.live_registry(note)[0]
    _, split = inventories(one, parts)
    without_first = split[1:]  # a cut took part 1 out of the program; the daemon answers its handle read-only
    wf = PartsWorkflowy({PROGRAM: note, P1: parts[0]})
    expected = registry.merged_registry(note, one)
    assert asyncio.run(registry.read_registry(wf, note, inventory=without_first)) == expected
    assert wf.reads == [P1]
    # The planner's pure reader takes it from what this process read for the same root revision.
    assert registry.registry_in_inventory(interface, without_first) == expected[0]
    registry._cache.clear()
    with pytest.raises(registry.RegistryError, match=r"\[ap:ARCH01\] is not uniquely present"):
        registry.registry_in_inventory(interface, without_first)
    wf.gone.add(P1)
    with pytest.raises(registry.RegistryError, match=r"Cannot read registry history at \[ap:ARCH01\]"):
        asyncio.run(registry.read_registry(wf, note, inventory=without_first))
    # Given only the open part, the pure reader refuses: a partial registry is never returned.
    with pytest.raises(registry.RegistryError, match="has 3 parts and 1 were read"):
        registry.merged_registry(note, [parts[2]])


def test_a_chain_that_does_not_hold_together_is_named():
    one, parts = layouts()
    with pytest.raises(registry.RegistryError, match="does not stand at place 2"):
        registry.history_rows([parts[0], part_note([conductor(16)], 3, [P1, P2]), parts[2]], [P1, P2, P3])
    other = conductor(7, report="[ap:RPNEW7]")
    other["authority"] = "someone else"
    third = part_note([other, *[conductor(n) for n in range(31, 41)]], 3, [P1, P2])
    with pytest.raises(registry.RegistryError, match=r"Session -007 differs between registry archive parts "
                                                     r"\[ap:ARCH01\] and \[ap:ARCH03\]"):
        registry.history_rows([parts[0], parts[1], third], [P1, P2, P3])


# --------------------------------------------------------------------------- every part stays a control record

def test_every_part_stays_a_control_record():
    one, parts = layouts()
    _, split = inventories(one, parts)
    split[0] = {**split[0], "name": split[0]["name"] + " #frozen", "tags": ["#frozen"]}  # a closed, frozen part
    rows = [{"uuid": "root", "id": "root", "parent_id": None, "name": "[ap:PROG01] Program", "tags": [], "note": ""},
            *[{**row, "id": row["uuid"]} for row in split]]
    control = oc_freeze.control_records(rows, "root")
    assert {row["id"]: control.get(row["id"]) for row in rows[1:]} == {row["id"]: "subtree" for row in rows[1:]}
    assert all(("fixture", "subtree") in oc_freeze.fixture_marks(row, "root") for row in rows[1:])


def test_the_writes_that_keep_the_parts_never_make_a_work_day():
    from oc_archive_inventory import inventory_row as normal
    vault, root = "f0000000-0000-4000-8000-000000000000", "a0000000-0000-4000-8000-000000000000"
    _, parts = layouts()
    rows = [normal({"id": root, "name": "[ap:PROG01] 🧊 PROGRAM · P #prog-root", "note": "", "parent_id": vault}),
            normal({"id": "part1", "name": f"{P1} {registry.ARCHIVE_TITLE} #frozen", "note": parts[0],
                    "parent_id": root}),
            normal({"id": "part2", "name": f"{P2} {registry.ARCHIVE_TITLE} · part 2", "note": parts[1],
                    "parent_id": root, "createdAt": "2026-11-24T15:00:00Z"})]

    def line(t, kind, verb="node.edit", **fields):
        return {"t": t, "verb": verb, "seam": verb, "kind": kind, "outcome": "accepted", "caller": None, "v": 1,
                "target": None, "parent": None, "ancestors": [], "tags": None, **fields}

    lines = [  # the writer closing part 1 and starting part 2 (close_part), then a row written into part 2
        line("2026-11-24T15:00:05Z", "create", verb="anchor.point.capture", parent=root, ancestors=[vault, root]),
        line("2026-11-24T15:00:10Z", "edit", target=root, ancestors=[vault, root]),
        line("2026-11-24T15:00:15Z", "freeze", verb="node.freeze", target="part1", ancestors=[vault, root, "part1"]),
        line("2026-11-25T15:00:00Z", "edit", verb="node.append_note", target="part2", ancestors=[vault, root, "part2"]),
    ]
    got = oc_freeze.work_days(lines, rows, root, zone="America/New_York")
    assert got["days"] == [] and got["counted"] == 0
    assert got["excluded"] == {"control": 2, "program_root": 1, "freeze_family": 1}
