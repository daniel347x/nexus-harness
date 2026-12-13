"""Focused W5-B.8 seam: preflight thinking levels come from the model catalog.

LG-353 removed oc_preflight's local five-item ``VARIANTS`` tuple; the canonical
efforts are read from ``model_catalog`` so a catalog edit needs no code edit.
"""
from __future__ import annotations

import model_catalog
import oc_preflight as preflight


class Report:
    def __init__(self):
        self.bad_rows = []
        self.ok_rows = []
        self.opencode = []
        self.claude = []
        self.antigravity = []

    def bad(self, label, detail=""):
        self.bad_rows.append((label, detail))

    def ok(self, label, detail=""):
        self.ok_rows.append((label, detail))

    def note(self, label, detail=""):
        pass


def _catalog_agent(monkeypatch):
    monkeypatch.setattr(preflight.oc_backend, "native_quick_worker", lambda agent: None)
    monkeypatch.setattr(preflight, "agent_file_variant", lambda agent: (True, None))
    monkeypatch.setattr(preflight, "claude_route", lambda agent: ("opencode", ""))


def test_no_local_thinking_level_tuple():
    assert not hasattr(preflight, "VARIANTS")


def test_rejects_a_level_the_catalog_does_not_name(monkeypatch):
    _catalog_agent(monkeypatch)
    r = Report()
    preflight.thinking_level_check(r, "cast row", "any-agent", "ultra", seat=False)
    assert [row[0] for row in r.bad_rows] == ["cast row thinking level"]
    assert "'ultra' is not one of " + "|".join(model_catalog.canonical_efforts()) in r.bad_rows[0][1]


def test_accepts_every_canonical_level(monkeypatch):
    _catalog_agent(monkeypatch)
    for level in model_catalog.canonical_efforts():
        r = Report()
        preflight.thinking_level_check(r, "cast row", "any-agent", level, seat=False)
        assert not r.bad_rows, (level, r.bad_rows)
        assert r.opencode == ["cast row"]
