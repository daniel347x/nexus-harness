"""Tests for oc_shelves.py concise default listing, single-shelf selection, and --all."""
from __future__ import annotations

import oc_shelves as sh


class FakeWorkflowy:
    def __init__(self, children_map, notes_map):
        self.children_map = children_map
        self.notes_map = notes_map
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        pass

    async def children(self, handle):
        self.calls.append(("children", handle))
        return self.children_map.get(handle, [])

    async def read_note(self, handle):
        self.calls.append(("read_note", handle))
        return "", self.notes_map.get(handle, "First line of note\nSecond line\nThird line")

    async def call(self, family, verb, params):
        self.calls.append((family, verb, params))
        return "ok"


def test_bare_shelves_lists_table_without_workflowy_io(monkeypatch, capsys):
    def boom(*a, **kw):
        raise AssertionError("bare shelves must not open Workflowy")

    monkeypatch.setattr(sh, "Workflowy", boom)
    sh.main([])
    out = capsys.readouterr().out
    assert "SHELVES (" in out
    assert "briefs" in out and "[ap:C1AZJS]" in out and "guidance-wc" in out
    assert "====" not in out

    sh.main(["--list"])
    assert capsys.readouterr().out == out


def test_positional_or_flag_shelf_fetches_one_shelf_with_cap_line_and_all(monkeypatch, capsys):
    kids = [{"uuid": f"u{i}", "name": f"[ap:K{i:05d}] Clause {i}"} for i in range(10)]
    wf = FakeWorkflowy({"[ap:X4QGQO]": kids}, {})
    monkeypatch.setattr(sh, "Workflowy", lambda: wf)

    sh.main(["clauses"])
    out = capsys.readouterr().out
    assert "Worker Clauses — Dan's own" in out
    assert "[ap:K00000] Clause 0" in out
    assert "K00000  [ap:K00000]" not in out  # no duplicate AP core
    assert "[ap:K00007]" in out and "[ap:K00008]" not in out
    assert "+2 more children · --all" in out
    assert [c for c in wf.calls if c[0] == "children"] == [("children", "[ap:X4QGQO]")]

    wf.calls.clear()
    sh.main(["--shelf", "clauses", "--all"])
    all_out = capsys.readouterr().out
    assert "[ap:K00009]" in all_out and "+2 more" not in all_out


def test_all_without_shelf_fetches_every_shelf_and_modal_without_all_pushes_modal_only(monkeypatch, capsys):
    kids = [{"uuid": "u0", "name": "[ap:ITEM01] Item"}]
    wf = FakeWorkflowy({h: kids for _, _, h in sh.SHELVES}, {})
    monkeypatch.setattr(sh, "Workflowy", lambda: wf)

    sh.main(["--modal"])
    modal_out = capsys.readouterr().out
    assert "SHELVES (" in modal_out and "modal ← 8 shelves, union" in modal_out
    assert not [c for c in wf.calls if c[0] in ("children", "read_note")]

    wf.calls.clear()
    sh.main(["--all"])
    all_out = capsys.readouterr().out
    assert len([c for c in wf.calls if c[0] == "children"]) == len(sh.SHELVES)
    assert "Brief Templates" in all_out and "guidance-wc" not in all_out
