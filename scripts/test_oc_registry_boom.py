"""Offline boom readers across live root rows and the Conductor sessions archive fixture.

Every case builds the same program twice — all rows in the root note (before the move) and the closed rows in the
untagged `conductor_sessions_archive` fixture (after it) — then asserts that what a reader actually sees is
unchanged: the registry Conductors, historical reports and Briefs, the normalized packet story, the delta, the
tool-mode sessions index, the named view and the `--records` line. The archive fixture is never mistaken for a
story working note, and an unreadable archive is always said out loud. No live Workflowy, model or database call
is made.
"""
import asyncio
import copy
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
import yaml

import oc_registry
import oc_running
import oc_view
import oc_view_reports as R
import oc_view_run
import oc_view_sources as SRC
import oc_view_story as S

PROGRAM = "[ap:PROG01]"
ARCHIVE = "[ap:ARCH01]"
NOW = 1_794_000_000
COUNT = 12


# --------------------------------------------------------------------------- the same program, two layouts

def conductor(number, *, count=COUNT):
    """One registry row: every Conductor but the newest handed off, each with its own Report and Brief."""
    return {"number": number, "opencode_session_id": f"ses_{number}",
            "entry_action": "resume", "human_present": True, "authority": "[ap:AUTH01]",
            "state": "running" if number == count else "handed_off",
            "report": f"[ap:RP{number:04d}]",
            "briefs": [f"[ap:BRIEF{number:04d}]"]}


def rows(count=COUNT):
    return [conductor(number, count=count) for number in range(1, count + 1)]


def root_note(registry_rows, *, pointer=False, version=1):
    interface = {"schema_version": 1, "seeded_by": "human", "seal": None,
                 "sessions": copy.deepcopy(list(registry_rows))}
    if pointer:
        interface["sessions_archive"] = ARCHIVE
        interface["sessions_archive_version"] = version
    note = "```yaml\n" + yaml.safe_dump({"program_interface": interface}, sort_keys=False, allow_unicode=True) + "```\n"
    return "Root prose stays whole.\n" + note + "Other prose.\n"


def archive_note(registry_rows):
    """The bare YAML every writer produces: no fence, its own program pointer."""
    return yaml.safe_dump({oc_registry.ARCHIVE_KEY: {"schema_version": 1, "program": PROGRAM,
                                                     "sessions": copy.deepcopy(list(registry_rows))}},
                          sort_keys=False, allow_unicode=True)


def uid(number):
    return f"{number:08d}-1111-4111-8111-111111111111"


def packet_row(number, core, title, note="", *, parent=1, tags=(), created=None, modified=None):
    return {"id": uid(number), "name": f"[ap:{core}] {title}" + "".join(" #" + tag for tag in tags),
            "parent_id": uid(parent), "note": note,
            "created_at": NOW - 5000 if created is None else created,
            "modified_at": NOW - 1000 if modified is None else modified, "completed": False}


def program_rows(registry_rows, *, migrated, count=COUNT, live_numbers=None):
    """The program's observed rows as one gather sees them, before or after the archive move."""
    keep = {count} if live_numbers is None else set(live_numbers)
    live = [row for row in registry_rows if not migrated or int(row["number"]) in keep]
    root = packet_row(1, "PROG01", "Program: keep the whole registry readable", root_note(live, pointer=migrated))
    root["parent_id"] = None
    packet = [root]
    if migrated:
        packet.append(packet_row(900, "ARCH01", oc_registry.ARCHIVE_TITLE, archive_note(registry_rows)))
    for number in range(1, count + 1):
        packet.append(packet_row(100 + number, f"BRIEF{number:04d}", f"Brief {number}",
                                 f"BRIEF BODY {number}", tags=["prog-brief"]))
        packet.append(packet_row(200 + number, f"RP{number:04d}", f"Report {number}",
                                 f"REPORT BODY {number}\n\n## Dated continuation\nCONTINUATION BODY {number}\n",
                                 tags=["prog-report--expand"]))
    return packet


def scry(packet):
    """A complete scry reply: root plus every descendant, each with a string note."""
    children = {}
    for row in packet:
        if row.get("parent_id") is not None:
            children.setdefault(row["parent_id"], []).append(row)

    def branch(row):
        return {**row, "children_status": "complete",
                "children": [branch(child) for child in children.get(row["id"], [])]}

    return {"root": packet[0], "children": [branch(child) for child in children.get(packet[0]["id"], [])],
            "node_count": len(packet), "export_root_children_status": "complete"}


class GatherWF:
    """A Workflowy client serving one complete gather scry, plus read_note for the fallback paths."""

    def __init__(self, packet, *, archive=None, archive_error=None):
        self.packet = packet
        self.notes = {PROGRAM: packet[0]["note"]}
        self.names = {PROGRAM: packet[0]["name"]}
        if archive is not None:
            self.notes[ARCHIVE] = archive
            self.names[ARCHIVE] = oc_registry.ARCHIVE_TITLE
        self.archive_error = archive_error
        self.calls = []
        self.reads = []

    async def call(self, family, verb, params):
        self.calls.append((family, verb, copy.deepcopy(params)))
        if (family, verb) == ("node", "scry") and params.get("root_handle") == PROGRAM:
            assert params["include_archives"] is False  # the root is read live-only; archived subtrees are named
            return json.dumps(scry(self.packet))
        if (family, verb) == ("anchor", "dock.peek") and params.get("dock_handle") == PROGRAM:
            return json.dumps({"rows": [{"uuid": row["id"], "parent_id": row["parent_id"], "name": row["name"]}
                                        for row in self.packet[1:]]})
        raise AssertionError((family, verb, params))

    async def read_note(self, handle):
        self.reads.append(handle)
        if handle == ARCHIVE and self.archive_error:
            raise RuntimeError(self.archive_error)
        return self.names.get(handle, handle), self.notes[handle]

    async def children(self, handle):
        return []


class CacheWF:
    """The `--records` probe: depth-0 cache scries keyed by handle, never a live read."""

    def __init__(self, notes, *, fail=()):
        self.notes = dict(notes)
        self.fail = set(fail)
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def call(self, family, verb, params):
        self.calls.append((family, verb, copy.deepcopy(params)))
        handle = params["root_handle"]
        if handle in self.fail:
            return json.dumps({"success": False, "error": "absent from cache"})
        return json.dumps({"root": {"id": uid(1), "name": handle + " title", "note": self.notes[handle]}})

    async def read_note(self, handle):
        if handle in self.fail:
            raise RuntimeError("the fixture is gone")
        return handle + " title", self.notes[handle]


class RootReadWF:
    """`oc_running.read_running_roots`: the size header and the note, nothing else."""

    def __init__(self, note):
        self.note = note
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def call(self, family, verb, params):
        self.calls.append((family, verb, copy.deepcopy(params)))
        assert (family, verb) == ("node", "read")
        if params.get("size_only"):
            return "[name: not editable] [ap:PROG01] Program\n  900 bytes"
        return self.note


@pytest.fixture(autouse=True)
def clear_registry_cache():
    oc_registry._cache.clear()
    yield
    oc_registry._cache.clear()


def gathered(packet, **kwargs):
    wf = GatherWF(packet, **kwargs)
    result = asyncio.run(S.gather_program(PROGRAM, wf=wf, current={"text": "", "messages": [], "errors": []}))
    return result, wf


def merged_all(all_rows=None, *, live=None):
    all_rows = rows() if all_rows is None else all_rows
    live = [all_rows[-1]] if live is None else live
    return oc_registry.merged_registry(root_note(live, pointer=True), archive_note(all_rows))


# --------------------------------------------------------------------------- packet story, delta

def spine(text):
    """The packet's `## Registry spine` block, which is what the registry itself contributes."""
    start = text.index("## Registry spine")
    end = text.index("\n## ", start + 3)
    return text[start:end]


def test_registry_story_is_identical_after_the_closed_rows_move():
    all_rows = rows()
    before = S.select_sources(program_rows(all_rows, migrated=False), {"sessions": all_rows})
    interface, _merged = merged_all(all_rows)
    after = S.select_sources(program_rows(all_rows, migrated=True), interface)
    assert [entry["number"] for entry in after["registry"]] == list(range(1, COUNT + 1))
    assert after["registry"] == before["registry"]
    assert after["watermark"] == before["watermark"] == {"conductor": COUNT, "report": "[ap:RP0012]",
                                                         "modifiedAt": NOW - 1000}
    assert after["reportVersions"] == before["reportVersions"]
    assert spine(after["text"]) == spine(before["text"])
    assert "Conductor -001 · ses_1 · report: [ap:RP0001]" in spine(after["text"])
    assert [item["conductor"] for item in after["items"] if item["class"] == "report"] == \
        [item["conductor"] for item in before["items"] if item["class"] == "report"] == list(range(1, COUNT + 1))
    assert sorted((item["id"], item["text"]) for item in after["items"] if item["class"] != "program") == \
        sorted((item["id"], item["text"]) for item in before["items"] if item["class"] != "program")
    assert all(f"REPORT BODY {number}\n" in after["text"] for number in range(1, COUNT + 1))
    assert after["qualifications"] == before["qualifications"]
    historical = [item for item in after["items"] if item["class"] == "brief" and item["section"] == "history"]
    assert [item["conductor"] for item in historical] == list(range(1, COUNT))
    assert all(item["attribution"] == "historical Brief, not current instructions" for item in historical)


def test_the_archive_fixture_is_never_a_story_working_note():
    all_rows = rows()
    interface, _merged = merged_all(all_rows)
    result = S.select_sources(program_rows(all_rows, migrated=True), interface)
    assert not any(item["id"] == uid(900) for item in result["items"])
    assert uid(900) not in result["cut"]["nodes"]
    assert oc_registry.ARCHIVE_TITLE not in result["text"]
    assert "conductor_sessions_archive" not in result["text"]
    packet = program_rows(all_rows, migrated=True)
    packet[1]["note"] = "```yaml\n" + packet[1]["note"] + "```\n"
    fenced, _wf = gathered(packet)
    assert not any(item["id"] == uid(900) for item in fenced["items"])


def test_delta_from_the_pre_migration_cut_offers_no_new_records():
    all_rows = rows()
    before = S.select_sources(program_rows(all_rows, migrated=False), {"sessions": all_rows})
    interface, _merged = merged_all(all_rows)
    delta = S.select_sources(program_rows(all_rows, migrated=True), interface,
                             previous_cut=before["cut"], delta=True)
    # Only the root note really changed (the pointer and the compacted rows live in it); no record is re-offered.
    assert delta["changed"] is True
    assert [item for item in delta["items"] if item["class"] in ("report", "brief", "decision")] == []
    assert delta["registry"] == before["registry"]
    assert delta["watermark"] == before["watermark"]
    assert spine(delta["text"]) == spine(before["text"])


def test_gather_takes_the_archive_child_from_its_own_scry_with_no_second_read():
    result, wf = gathered(program_rows(rows(), migrated=True), archive=archive_note(rows()))
    assert [entry["number"] for entry in result["registry"]] == list(range(1, COUNT + 1))
    assert result["coverage"]["missing"] == []
    assert sum(item["class"] == "report" for item in result["items"]) == COUNT
    assert "REPORT BODY 1\n" in result["text"]       # a closed Conductor's report is still evidence
    assert wf.reads == []                            # the fixture's note came with the one scry
    assert [call[1] for call in wf.calls] == ["scry", "dock.peek"]
    assert oc_registry.ARCHIVE_TITLE not in result["text"]


def test_gather_reads_the_fixture_once_when_the_scry_does_not_carry_it():
    packet = [row for row in program_rows(rows(), migrated=True) if row["id"] != uid(900)]
    result, wf = gathered(packet, archive=archive_note(rows()))
    assert [entry["number"] for entry in result["registry"]] == list(range(1, COUNT + 1))
    assert wf.reads == [ARCHIVE]


def test_gather_says_an_unreadable_archive_and_keeps_the_live_rows():
    packet = [row for row in program_rows(rows(), migrated=True) if row["id"] != uid(900)]
    result, _wf = gathered(packet, archive_error="the fixture is gone")
    missing = [entry for entry in result["coverage"]["missing"] if entry.get("class") == "registry"]
    assert missing and "archive unreadable" in missing[0]["reason"]
    assert [entry["number"] for entry in result["registry"]] == [COUNT]
    assert result["coverage"]["status"] == "partial"


# --------------------------------------------------------------------------- records, named view, tool mode, running

def test_records_keep_the_newest_closed_rows_briefs_and_never_read_live():
    newest = dict(rows()[-1], briefs=[f"[ap:B{number}]" for number in range(1, 5)])
    note = root_note([newest], pointer=True)
    legacy = oc_view.program_records(note)
    assert legacy.startswith("records: ") and "Briefs [ap:B1] [ap:B2] [ap:B3] +1 more" in legacy
    assert "StageConfiguration none" in legacy and legacy.endswith("seal none")
    # Every root row closed: the root-only legacy line cannot see the Briefs, the resolved interface can.
    closed = root_note([], pointer=True)
    assert "Briefs none" in oc_view.program_records(closed)
    merged_closed, _rows = oc_registry.merged_registry(closed, archive_note([newest]))
    assert "Briefs [ap:B1] [ap:B2] [ap:B3] +1 more" in oc_view.program_records(closed, interface=merged_closed)
    wf = CacheWF({PROGRAM: note, ARCHIVE: archive_note([newest])})
    with patch.object(oc_view, "Workflowy", return_value=wf):
        found, notes = asyncio.run(oc_view.read_program_records([PROGRAM]))
    assert found[PROGRAM] == legacy and notes == []
    assert [call[1] for call in wf.calls] == ["scry", "scry"]   # root and its fixture, both cache reads


def test_records_say_a_broken_archive_and_still_answer_from_the_live_rows():
    note = root_note([rows()[-1]], pointer=True)
    wf = CacheWF({PROGRAM: note}, fail={ARCHIVE})
    with patch.object(oc_view, "Workflowy", return_value=wf):
        found, notes = asyncio.run(oc_view.read_program_records([PROGRAM]))
    assert found[PROGRAM].startswith("records: ") and "Briefs [ap:BRIEF0012]" in found[PROGRAM]
    assert any("Conductor sessions archive is unreadable" in note for note in notes)


def test_purpose_probe_needs_the_newest_row_even_when_every_root_row_closed():
    closed = root_note([], pointer=True)
    wf = CacheWF({PROGRAM: closed, ARCHIVE: archive_note(rows())})
    run = {"target": PROGRAM, "row": {"card": None}}
    previous = {"cardPurpose": None,
                "purposeSources": [{"id": uid(100 + COUNT), "handle": "[ap:BRIEF0012]", "class": "brief"}]}
    # The newest Brief still names the current purpose, through the archive, with no live row left.
    assert asyncio.run(oc_view_run._purpose_probe(wf, run, previous, {})) is False
    other = {"cardPurpose": None,
             "purposeSources": [{"id": uid(100 + COUNT), "handle": "[ap:BRIEF0001]", "class": "brief"}]}
    assert asyncio.run(oc_view_run._purpose_probe(wf, run, other, {})) is True


def test_named_view_keeps_every_conductor_and_its_report_after_the_move(monkeypatch):
    import oc_seal_ledger
    import oc_seal_status
    all_rows = rows()
    view = GatherWF(program_rows(all_rows, migrated=True), archive=archive_note(all_rows))
    monkeypatch.setattr(oc_seal_status, "sealed_now", AsyncMock(return_value=("none", "no seal")))
    monkeypatch.setattr(oc_seal_ledger, "read", lambda: {})
    info = asyncio.run(oc_view.load_program(view, PROGRAM, compact=True, pointers=False))
    assert info["error"] == ""
    assert [row["number"] for row in info["registry"]] == list(range(1, COUNT + 1))
    assert info["root_name"].startswith("[ap:PROG01] Program")
    closed_view = GatherWF(program_rows(all_rows, migrated=True, live_numbers=[]), archive=archive_note(all_rows))
    closed = asyncio.run(oc_view.load_program(closed_view, PROGRAM, compact=True, pointers=False))
    assert closed["error"] == "" and closed["registry"] == info["registry"]   # every row closed, none lost

    entry = SimpleNamespace(key=("program", PROGRAM), numbers={}, conductors=[])

    class Inventory:
        by_id = {}

        def workers(self, _entry):
            return []

    args = SimpleNamespace(conductors=3, finished=5, workers=None, no_workflowy=False, lines=10)
    accounts = {"accounts": {}, "calls": 0, "notes": []}
    with patch.object(R, "fetch_accounts", AsyncMock(return_value=accounts)) as fetch:
        lines, emitted = asyncio.run(R.program_reports(Inventory(), entry, info, args, True, {},
                                                       lambda sid: [], oc_view.ago))
    text = "\n".join(lines)
    assert "-010" in text and "-011" in text                 # the two closed Conductors stay listed
    assert "last 3 of 12" in text
    requested = [request["handle"] for request in fetch.call_args.args[0]]
    assert "[ap:RP0010]" in requested and "[ap:RP0011]" in requested
    assert emitted == set()


def test_tool_mode_sessions_index_lists_the_same_conductors_after_the_move():
    all_rows = rows()
    interface, _merged = merged_all(all_rows)
    before = SRC.session_lines([], S._normal_registry({"sessions": all_rows}), usage_db=None)
    after = SRC.session_lines([], S._normal_registry(interface), usage_db=None)
    assert after["lines"] == before["lines"]
    numbered = [line for line in after["lines"] if " · Conductor (from title) · " in line]
    assert len(numbered) == COUNT
    for number in (1, COUNT):
        line = next(line for line in numbered if line.startswith(f"- ses_{number} ·"))
        assert f" · trimmed · -{number:03d}" in line


def test_running_roots_reads_live_rows_only():
    note = root_note([rows()[-1]], pointer=True)
    wf = RootReadWF(note)
    with patch.object(oc_view, "Workflowy", return_value=wf):
        facts, notes = asyncio.run(oc_running.read_running_roots([PROGRAM]))
    assert notes == []
    assert [row["number"] for row in facts[PROGRAM]["registry_rows"]] == [COUNT]
    assert facts[PROGRAM]["registry"] == [f"ses_{COUNT}"]
    assert [call[1] for call in wf.calls] == ["read", "read"]   # the size header, then the note
