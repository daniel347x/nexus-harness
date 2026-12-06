"""Headless node.read compatibility across the four companion reader paths."""
import asyncio
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from oc_common import WorkflowyHTTP
from oc_registry import sessions_block
from oc_seal import read_node
from oc_view import Workflowy
from oc_view_reports import read_accounts
from oc_view_story import _read_reference
from workflowy_read import split_node_read


ARCHIVE = (
    "⚠️⚠️⚠️ ARCHIVED NODE: NOT IN WORKFLOWY. Served read-only from export file "
    "example.json (exported 2026-12-03T02:35:00Z). Tell the human."
)
ELISION = (
    "📦 Archive elision: 14 note bodies are elided from resident memory; "
    "0 originals were loaded temporarily for this result. "
    "Self/tree sizes count original content, not RAM."
)
NAME = "[name: not editable] [ap:C7UI0E] 📦 🗃️ Conductor sessions archive #frozen"
UUID = "d5803c4a-3f36-4a28-a93a-83527c0d7a93"
NOTE = "conductor_sessions_archive:\n  sessions:\n    - number: 1\n      state: stopped\n"
PREFIXES = [
    pytest.param("", False, id="live"),
    pytest.param(ARCHIVE + "\n", True, id="one-archive-banner"),
    pytest.param(ARCHIVE + "\n" + ELISION + "\n", True, id="real-two-line-prefix"),
    pytest.param(ARCHIVE + "\n" + ARCHIVE + "\n" + ELISION + "\n", True, id="leading-sequence"),
    pytest.param(ELISION + "\n", False, id="elision-is-not-archive-status"),
    pytest.param(ELISION + "\n" + ARCHIVE + "\n" + ELISION + "\n", True, id="mixed-leading-sequence"),
]


def reply(prefix, note=NOTE):
    return prefix + NAME + "\n\n" + note


class ReplyClient:
    def __init__(self, text):
        self.text = text

    async def read_note_text(self, handle):
        return self.text

    async def call(self, family, verb, params):
        if verb == "ancestors":
            return json.dumps({"success": True, "rows": [{"id": UUID}]})
        if verb == "scry":
            raise RuntimeError("Exercise the supported node.read fallback")
        if verb == "read":
            return self.text
        if family == "glimpse":
            return "# [12345678] Report\n"
        raise AssertionError((family, verb, params))


@pytest.mark.parametrize("prefix, archived", PREFIXES)
@pytest.mark.parametrize("client_type", [Workflowy, WorkflowyHTTP])
def test_shared_reader_keeps_yaml_boundary(prefix, archived, client_type):
    client = client_type.__new__(client_type)
    client.read_note_text = ReplyClient(reply(prefix)).read_note_text
    name, note = asyncio.run(client.read_note(UUID))
    assert (name, note) == (NAME, "\n" + NOTE)
    assert len(sessions_block(note, archive=True)[2]) == 1


@pytest.mark.parametrize("prefix, archived", PREFIXES)
def test_seal_reader_keeps_name_note_and_archive_status(prefix, archived):
    result = asyncio.run(read_node(ReplyClient(reply(prefix)), UUID))
    assert result == {"error": None, "detail": None, "archived": archived, "name": NAME, "note": "\n" + NOTE}


@pytest.mark.parametrize("prefix, archived", PREFIXES)
def test_report_reader_keeps_account_boundary_and_archive_label(prefix, archived):
    result = asyncio.run(read_accounts([{"handle": UUID, "report": True}], client=ReplyClient(reply(prefix))))
    assert result["notes"] == []
    assert result["accounts"][UUID] == {
        "source": UUID, "text": NOTE.strip(),
        "kind": "report note" + (" (archived)" if archived else ""),
    }


@pytest.mark.parametrize("prefix, archived", PREFIXES)
def test_story_reference_fallback_keeps_note_and_provenance(prefix, archived):
    result = asyncio.run(_read_reference(ReplyClient(reply(prefix)), UUID, 7))
    assert result["name"] == NAME
    assert result["note"] == NOTE
    assert result["order"] == 7
    assert bool(result.get("_archive_banner")) is archived


@pytest.mark.parametrize("prefix, archived", PREFIXES)
@pytest.mark.parametrize("note", ["", "\n", "  first line\t \n\nlast line  \n\n", "[note: 3 lines]\n1 | text\n"])
def test_splitter_preserves_name_and_every_remaining_character(prefix, archived, note):
    text = prefix + NAME + "\n" + note
    assert split_node_read(text) == (archived, NAME, note)


@pytest.mark.parametrize("name", [
    "⚠️ This node is unavailable",
    "📦 Archive elision: a description of the feature",
    "⚠️⚠️⚠️ ARCHIVED NODES are discussed here",
    "ARCHIVED NODE: ordinary prose without the daemon marker",
    "  " + ARCHIVE,
    "",
])
def test_splitter_stops_at_the_first_non_banner_even_when_blank(name):
    text = name + "\n" + ARCHIVE + "\n" + ELISION + "\n\noriginal body\n"
    assert split_node_read(text) == (False, name, text.partition("\n")[2])
    assert split_node_read(ARCHIVE + "\n" + text) == (True, name, text.partition("\n")[2])


@pytest.mark.parametrize("text, expected", [
    ("", (False, "", "")),
    (NAME, (False, NAME, "")),
    (ARCHIVE, (True, "", "")),
    ("⚠️⚠️⚠️ ARCHIVED NODE\n" + NAME, (True, NAME, "")),
    ("⚠️⚠️⚠️ ARCHIVED NODE · fixture archive\n" + NAME, (True, NAME, "")),
    (ELISION.replace("14 note bodies are", "1 note body is").replace("0 originals were", "1 original was")
     + "\n" + NAME + "\n\nbody", (False, NAME, "\nbody")),
])
def test_splitter_empty_legacy_and_singular_forms(text, expected):
    assert split_node_read(text) == expected


@pytest.mark.parametrize("client_type", [Workflowy, WorkflowyHTTP])
def test_whole_note_reader_preserves_banner_like_note_lines_and_blank_bytes(client_type):
    note = "\n  leading indentation\t\n\n" + ARCHIVE + "\n" + ELISION + "\n\n"
    client = client_type.__new__(client_type)
    client.read_note_text = ReplyClient(reply(ARCHIVE + "\n" + ELISION + "\n", note)).read_note_text
    assert asyncio.run(client.read_note(UUID)) == (NAME, "\n" + note)
    assert asyncio.run(read_node(client, UUID))["note"] == "\n" + note


@pytest.mark.parametrize("error", [
    {"error": {"code": "not_found", "message": "No such node"}},
    {"success": False, "error": {"code": "not_found", "message": "No such node"}},
])
def test_structured_errors_stay_errors(error):
    client = WorkflowyHTTP.__new__(WorkflowyHTTP)
    client.read_note_text = ReplyClient(json.dumps(error)).read_note_text
    with pytest.raises(RuntimeError, match="not_found"):
        asyncio.run(client.read_note(UUID))
    # Contract C typed error code: not_found is unreadable, never retried as transient.
    assert asyncio.run(read_node(client, UUID))["error"] == "unreadable"
    accounts = asyncio.run(read_accounts([{"handle": UUID, "report": True}], client=ReplyClient(json.dumps(error))))
    assert accounts["accounts"] == {}
    assert accounts["notes"]
    with pytest.raises(RuntimeError):
        asyncio.run(_read_reference(ReplyClient(json.dumps(error)), UUID, 0))
