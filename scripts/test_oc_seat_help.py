"""Offline tests pinning concise `oc_seat` top-level and subcommand `--help` outputs (WIOHDG C1 Leg 2)."""
from __future__ import annotations

from pathlib import Path

import pytest

import oc_seat


ROOT = Path(__file__).resolve().parents[1]

SUBCOMMAND_BUDGETS: dict[str, int] = {
    "create": 1400,
    "fork": 2500,
    "forks": 600,
    "quick": 3600,
    "report": 2800,
    "dispatch": 2400,
    "socket": 500,
    "state": 500,
    "info": 600,
    "resume": 1000,
    "list": 500,
    "cancel": 600,
    "close": 500,
    "resolve": 500,
}

EXPECTED_FLAGS: dict[str, set[str]] = {
    "create": {
        "--after-refusal", "--agent", "--allow-gpt62", "--cwd", "--json",
        "--manifest-ap", "--model", "--program", "--role", "--variant",
    },
    "fork": {
        "--base", "--before", "--cwd", "--json", "--keep-open", "--key", "--model",
        "--no-auto-resume", "--no-wait", "--note", "--override-context", "--parent-seat",
        "--queue", "--return", "--row", "--self", "--socket", "--target", "--title",
        "--title-file", "--variant",
    },
    "forks": {"--json"},
    "quick": {
        "--after-refusal", "--agent", "--allow-gpt62", "--before", "--cwd", "--fork-from",
        "--fork-self", "--helper", "--json", "--keep-open", "--key", "--ladder", "--map",
        "--map-levels", "--model", "--no-auto-resume", "--no-chinese", "--no-map", "--no-wait",
        "--override-context", "--parent-seat", "--program", "--queue", "--row", "--socket",
        "--standing-role", "--target", "--title", "--title-file", "--variant",
    },
    "report": {
        "--fork-kind", "--fork-session", "--human-file", "--manager-session-id",
        "--manager-session-num", "--manager-session-sub", "--no-human", "--pending-program-ap",
        "--pending-reason", "--pending-reason-file", "--program-item", "--program-json",
        "--receipt", "--report-file", "--report-json", "--ring-mode", "--ring-reason",
        "--ring-reason-file", "--route-kind", "--route-summary", "--route-summary-file",
        "--title", "--title-file",
    },
    "dispatch": {
        "--after-refusal", "--agent", "--allow-gpt62", "--cwd", "--json", "--keep-open",
        "--key", "--ladder", "--lead", "--model", "--no-auto-resume", "--no-wait",
        "--program", "--queue", "--row", "--socket", "--target", "--title", "--title-file",
        "--variant",
    },
    "socket": {"--json"},
    "state": {"--json"},
    "info": {"--json", "--tail"},
    "resume": {"--follow-up", "--json", "--model", "--variant"},
    "list": {"--json", "--program", "--role"},
    "cancel": {"--note", "--note-file"},
    "close": set(),
    "resolve": {"--json"},
}

TOP_LEVEL_BUDGET = 2600


def _subparsers():
    ap = oc_seat.parser()
    ap.prog = "oc_seat.py"
    sub = next(a for a in ap._actions if hasattr(a, "choices") and isinstance(a.choices, dict))
    for name, sp in sub.choices.items():
        sp.prog = f"oc_seat.py {name}"
    return ap, sub.choices


def test_top_level_seat_help_is_concise_and_lists_all_subcommands(monkeypatch):
    monkeypatch.setenv("COLUMNS", "80")
    ap, subs = _subparsers()
    text = ap.format_help()
    assert len(text.encode("utf-8")) <= TOP_LEVEL_BUDGET, f"top-level help grew to {len(text.encode('utf-8'))} B"
    assert set(subs) == set(SUBCOMMAND_BUDGETS)
    for name in SUBCOMMAND_BUDGETS:
        assert name in text
    assert "--help-full" not in text


@pytest.mark.parametrize("name", sorted(SUBCOMMAND_BUDGETS), ids=sorted(SUBCOMMAND_BUDGETS))
def test_subcommand_help_is_concise_and_lists_every_option(monkeypatch, name):
    monkeypatch.setenv("COLUMNS", "80")
    _, subs = _subparsers()
    sp = subs[name]
    text = sp.format_help()
    size = len(text.encode("utf-8"))
    assert size <= SUBCOMMAND_BUDGETS[name], f"{name} --help is {size} B > {SUBCOMMAND_BUDGETS[name]} B"
    assert "--help-full" not in text

    actual_flags = {opt for action in sp._actions for opt in action.option_strings if opt not in ("-h", "--help")}
    assert actual_flags == EXPECTED_FLAGS[name]
    for opt in sorted(actual_flags):
        assert opt in text, f"{opt} missing from `seat {name} --help`"


def test_main_help_exits_zero_with_concise_output(monkeypatch, capsys):
    monkeypatch.setenv("COLUMNS", "80")
    for argv, budget in ((["--help"], TOP_LEVEL_BUDGET), (["quick", "--help"], SUBCOMMAND_BUDGETS["quick"])):
        with pytest.raises(SystemExit) as raised:
            oc_seat.main(argv)
        assert raised.value.code == 0
        out = capsys.readouterr().out
        assert len(out.encode("utf-8")) <= budget


def test_docs_hold_moved_seat_prose_and_diagnostics_pointer():
    reference = (ROOT / "docs/REFERENCE.md").read_text(encoding="utf-8")
    host = (ROOT / "docs/claude-headless-host.md").read_text(encoding="utf-8")
    assert "seat info agy-UUID --diagnostics" in reference
    assert "docs/claude-headless-host.md" in reference
    assert "### Seat CLI (`scripts/oc_seat.py`, `oc.sh seat`)" in host
    assert "info [--tail N]" in host
    assert "## Seat bases, follow-ups and live model preflight" in reference
    for needle in ("oc_pack.parse_manifest", "[ap:BQP053]", "record_first_input", "/api/model"):
        assert needle in reference, needle
