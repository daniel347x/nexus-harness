"""Tests pinning concise --help size, option completeness, and doc pointers for steer, view, and quick (W1 C2)."""
from __future__ import annotations

from pathlib import Path
import re
import sys

import pytest

import oc_quick
import oc_steer
import oc_view

ROOT = Path(__file__).resolve().parents[1]


STEER_FLAGS = (
    "--help", "--manager", "--file", "--rules", "--asks", "--writes", "--note", "--note-id",
    "--adds-file", "--allocator", "--tripwire", "--desk", "--under", "--sid", "--session",
    "--remember", "--record", "--socket", "--fallback-program", "--force", "--no-reminder", "--queue", "--max",
    "--deliver-wait", "--dry-run", "--model", "--variant", "--queue-class", "--queue-care",
    "--queue-care-file", "--queue-note", "--queue-note-file", "--queue-hold", "--queue-hold-file",
    "--keep-hold",
)

VIEW_FLAGS = (
    "--help", "--since", "--json", "-v", "--verbose", "--all", "--no-summary", "--refresh",
    "--tools", "--answer-agent", "--research-agent", "--helper-agent", "--combiner-model",
    "--check-model", "--no-chinese", "--wait", "--wait-on", "--summary-model", "--find",
    "--find-file", "--find-agent", "--hint", "--hint-file", "--standalone", "--asked", "--answer",
    "--limit", "--keep-under", "--prompt-author", "--running", "--verify-programs", "--records",
    "--title", "--title-file", "--sid", "--recent", "--r", "--bytes", "--full", "--detail",
    "--conductors", "--finished", "--lines", "--tab", "--modal", "--tags", "--workers",
    "--no-modal", "--no-workflowy", "--show-tools",
)

QUICK_FLAGS = (
    "--help", "--parent", "--title", "--title-file", "--job", "--full", "--brief-file", "--route",
    "--authority", "--authority-file", "--purpose", "--purpose-file", "--owed", "--owed-file",
    "--map", "--no-map", "--fork-from", "--before", "--worker", "--worker-speed",
    "--worker-thinking", "--row", "--model", "--conductor-speed", "--variant",
    "--conductor-thinking", "--continuations", "--board", "--session", "--dry-run", "--allow-gpt62",
    "--json", "--queue-class", "--queue-care", "--queue-care-file", "--queue-note",
    "--queue-note-file", "--queue-hold", "--queue-hold-file",
)


def _capture_help(monkeypatch, capsys, runner) -> str:
    monkeypatch.setenv("COLUMNS", "80")
    with pytest.raises(SystemExit) as raised:
        runner()
    assert raised.value.code == 0
    out = capsys.readouterr()
    assert not out.err
    return out.out


def _assert_all_flags(text: str, flags: tuple[str, ...]) -> None:
    missing = [flag for flag in flags if not re.search(rf"(?:^|[\s,]){re.escape(flag)}(?=[,\s=]|$)", text, re.M)]
    assert not missing, f"missing flags in --help: {missing}"


def test_steer_help_is_concise_and_lists_every_option(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["oc_steer.py", "--help"])
    text = _capture_help(monkeypatch, capsys, oc_steer.main)
    size = len(text.encode("utf-8"))
    assert size <= 2700, f"steer --help is {size} B:\n{text}"
    assert "docs/REFERENCE.md" in text
    assert "program" in text
    _assert_all_flags(text, STEER_FLAGS)


def test_view_help_is_concise_and_lists_every_option(monkeypatch, capsys):
    text = _capture_help(monkeypatch, capsys, lambda: oc_view.main(["--help"]))
    size = len(text.encode("utf-8"))
    assert size <= 4050, f"view --help is {size} B:\n{text}"
    assert "docs/REFERENCE.md" in text
    assert "program" in text
    _assert_all_flags(text, VIEW_FLAGS)


def test_quick_help_is_concise_and_lists_every_option(monkeypatch, capsys):
    text = _capture_help(monkeypatch, capsys, lambda: oc_quick.main(["--help"]))
    size = len(text.encode("utf-8"))
    assert size <= 2950, f"quick --help is {size} B:\n{text}"
    assert "docs/REFERENCE.md" in text
    _assert_all_flags(text, QUICK_FLAGS)


def test_moved_help_prose_lives_in_reference_doc():
    ref = (ROOT / "docs/REFERENCE.md").read_text(encoding="utf-8")
    for needle in (
        "## Steering: `oc.sh steer`",
        "--adds-file",
        "--desk",
        "--no-reminder",
        "--remember",
        "--modal {navigator,human,all,tags}",
        "--show-tools",
        "seed.skyview",
        "Contract C JSON receipt",
    ):
        assert needle in ref, f"missing moved prose in docs/REFERENCE.md: {needle}"
