"""Statements use the shared history reader, never its temporary YAML seam."""
import asyncio
import json
import threading
from types import SimpleNamespace

import pytest

import oc_allocator_statements as statements
from test_oc_allocator_statements import FakeWorkflowy


@pytest.mark.parametrize("unreadable", [False, True, "malformed"])
def test_p2_migrated_conductor_history_is_explicit_and_keeps_live_fallback(monkeypatch, capsys, unreadable):
    root, archive = "[ap:ROOT1]", "[ap:HIST1]"
    note = '''```yaml
policy: {profile: quick, worker: sol}
```
```yaml
program_interface:
  sessions_archive: "[ap:HIST1]"
  sessions_archive_version: 1
  sessions:
    - number: 3
      status: live
```
'''
    history = '''conductor_sessions_archive:
  schema_version: 1
  sessions:
    - number: 2
      status: closed
      execution: {model: anthropic/from-history, variant: max}
'''
    wf = FakeWorkflowy({root: note, archive: history})
    if unreadable:
        if unreadable == "malformed":
            wf.notes[archive] = history.replace("    - number: 2\n      status: closed", "    - status: closed")
        else:
            wf.fail_on = archive
        wf.notes[root] = note.replace("status: live", "status: live\n      execution: {model: openai/from-live}")
    original = statements.extract_yaml_block
    reads = []
    def without_seam(note, key, **kwargs):
        if key == "program_interface":
            assert kwargs == {"history": False}
        return original(note, key, **kwargs)
    monkeypatch.setattr(statements, "extract_yaml_block", without_seam)
    reader = statements.oc_registry.read_registry
    async def registry(client, source, **kwargs):
        reads.append((client, source, kwargs))
        return await reader(client, source, **kwargs)
    monkeypatch.setattr(statements.oc_registry, "read_registry", registry)
    result = asyncio.run(statements._program(wf, root))
    assert reads == [(wf, wf.notes[root], {"history": True, "cache": False})]
    assert result["conductor_model"] == ("openai/from-live" if unreadable else "anthropic/from-history#max")
    warning = capsys.readouterr().err
    if unreadable:
        assert "registry history at [ap:HIST1] is unreadable" in warning
        assert "returns live rows only" in warning
    else:
        assert warning == ""


def test_p2_statements_running_read_overlaps_notes_with_serial_parity(tmp_path, monkeypatch, capsys):
    from test_oc_allocator_statements import fixture_read
    wf = fixture_read()
    note_read = threading.Event()
    original = wf.read_note
    async def read_note(handle):
        if handle == "[ap:P]":
            note_read.set()
        return await original(handle)
    wf.read_note = read_note
    class Client:
        async def __aenter__(self):
            return wf
        async def __aexit__(self, *args):
            pass
    observed = {"sessions": [{"program": "[ap:P]", "role": "conductor",
                              "model": {"providerID": "openai", "id": "sol", "variant": "xhigh"}}]}
    calls = []
    def launch(arguments, timeout):
        calls.append(arguments)
        assert note_read.wait(10), "Note I/O must proceed while the independent fleet read is running."
        return observed
    configured = {"ladders": "ladders", "queue": "queue"}
    monkeypatch.setenv("OC_ALLOCATOR_STATE", str(tmp_path))
    monkeypatch.setattr(statements, "Workflowy", Client)
    monkeypatch.setattr(statements, "_settings", lambda *a: configured)
    monkeypatch.setattr(statements, "_launch", launch)
    monkeypatch.setattr(statements.time, "time", lambda: 42)
    expected = asyncio.run(statements.read(wf, configured, now=42, running=observed))
    note_read.clear()
    assert asyncio.run(statements._run(SimpleNamespace(verb="read", out=None))) == 0
    actual = json.loads(capsys.readouterr().out)
    assert actual == expected
    assert calls == [["view", "--running", "--json"]]
