"""Offline acceptance for the live-only root and its single full-history reader."""
import asyncio
import copy
import json

import pytest
import yaml

import oc_common
import oc_registry as registry
from oc_launch import compose_row

PROGRAM = "[ap:PROG01]"
ARCHIVE = "[ap:ARCH01]"


def root(rows=(), *, pointer=False):
    body = "".join(compose_row(number, "resume", False, "[ap:AUTH01]", ["[ap:BRIEF1]"], "    ")
                   .replace("state: registered", f"state: {state}") for number, state in rows)
    return ("Prose stays whole.\n```yaml\nprogram_interface:\n  schema_version: 1\n  seal: null\n"
            + ("  sessions:\n" + body if body else "  sessions: []\n")
            + (f'  sessions_archive: "{ARCHIVE}"\n  sessions_archive_version: 1\n' if pointer else "")
            + "```\nOther prose.\n")


class FakeWorkflowy:
    def __init__(self, note):
        self.notes = {PROGRAM: note}
        self.writes = []
        self.reads = []
        self.fail = None
        self.mutate_before_remove = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    async def read_note(self, handle):
        self.reads.append(handle)
        return handle, self.notes[handle]

    async def children(self, handle):
        return [{"uuid": ARCHIVE, "name": registry.ARCHIVE_TITLE}] if ARCHIVE in self.notes else []

    async def call(self, family, verb, params):
        self.writes.append((family, verb, copy.deepcopy(params)))
        if verb == "point.capture":
            assert family == "anchor" and not params.get("tags")
            assert ARCHIVE not in self.notes
            self.notes[ARCHIVE] = params["content"]
            result = {"success": True, "detail": {"ap_id": ARCHIVE}}
        elif verb == "edit":
            handle = params["node_handle"]
            before = self.notes[handle]
            assert before.count(params["note_search"]) == 1
            self.notes[handle] = before.replace(params["note_search"], params["note_replace"], 1)
            result = {"success": True}
        elif verb == "append_note":
            self.notes[params["node_handle"]] += params.get("separator", "\n") + params["text"]
            result = {"success": True}
        else:
            raise AssertionError((family, verb))
        if self.fail == verb:
            self.fail = None
            raise OSError("The reply was lost after the write")
        return json.dumps(result)


@pytest.fixture(autouse=True)
def clear_cache():
    """W4-A retired the archive reader and its compat caches; there is nothing to clear between tests."""
    yield


