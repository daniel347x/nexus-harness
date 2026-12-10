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
    """W4-A retired the archive reader and its process cache; there is nothing to clear between tests."""
    yield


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

