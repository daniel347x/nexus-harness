"""Offline tests pinning concise `oc_seat` top-level and subcommand `--help` outputs (WIOHDG C1 Leg 2)."""
from __future__ import annotations

from pathlib import Path

import pytest

import oc_seat


ROOT = Path(__file__).resolve().parents[1]

SUBCOMMAND_BUDGETS: dict[str, int] = {
    "create": 1400,
    "fork": 3200,
    "forks": 600,
    "quick": 4500,
    "report": 4000,   # the contracted structured report flags make the command's own help necessarily long
    "fork-reads": 800,
    "dispatch": 2700,
    "socket": 500,
    "wait": 1500,
    "state": 600,
    "info": 800,
    "resume": 2200,
    "list": 500,
    "cancel": 800,
    "close": 900,
    "resolve": 1400,
}

EXPECTED_FLAGS: dict[str, set[str]] = {
    "create": {"--program", "--agent", "--model", "--after-refusal", "--allow-gpt62", "--role", "--manifest-ap",
               "--variant", "--label", "--json"},
    "fork": {"--base", "--return-action", "--self", "--socket", "--return", "--note", "--max", "--allow-high-context",
             "--parent-seat", "--title", "--title-file", "--no-wait", "--timeout", "--force", "--variant", "--target",
             "--model", "--row", "--line", "--line-file", "--allow-gpt62", "--then-start", "--json"},
    "forks": {"--live", "--all"},
    "quick": {"--agent", "--socket", "--fork-self", "--forklift", "--kind", "--doorbell", "--max",
              "--allow-high-context", "--after-refusal", "--fork-from", "--before", "--map", "--no-map",
              "--map-levels", "--program", "--parent-seat", "--helper", "--model", "--variant", "--target", "--title",
              "--title-file", "--no-wait", "--timeout", "--force", "--row", "--standing-role", "--line",
              "--line-file", "--allow-gpt62", "--then-start", "--json"},
    "report": {"--receipt", "--title", "--title-file", "--human-file", "--no-human", "--report-file",
               "--report-json", "--fork-session", "--manager-session-num", "--manager-session-sub",
               "--manager-session-id", "--fork-kind", "--route-kind", "--route-summary", "--route-summary-file",
               "--ring-mode", "--ring-reason", "--ring-reason-file", "--pending-program-ap", "--pending-reason",
               "--pending-reason-file", "--program-json", "--program-item"},
    "fork-reads": {"--group", "--fork", "--max"},
    "dispatch": {"--agent", "--socket", "--program", "--lead", "--pre-pass", "--model", "--after-refusal",
                 "--variant", "--target", "--title", "--title-file", "--no-wait", "--timeout", "--force", "--row",
                 "--line", "--line-file", "--allow-gpt62", "--then-start", "--json"},
    "socket": set(),
    "wait": {"--socket", "--max", "--keep-others", "--force", "--fork", "--forklift", "--doorbell", "--tail", "--all"},
    "state": {"--json"},
    "info": {"--tail", "--diagnostics", "--relay"},
    "resume": {"--socket", "--check-only", "--no-wait", "--timeout", "--window", "--land-by", "--force", "--variant",
               "--model", "--extend", "--row", "--line", "--line-file", "--json"},
    "list": {"--program", "--all"},
    "cancel": {"--note", "--note-file"},
    "close": {"--force", "--why", "--decider"},
    "resolve": {"--note", "--note-file", "--incident", "--recovery", "--all-escalations", "--release-input",
                "--clear-infrastructure"},
}

DOC_POINTER_SUBCOMMANDS = set(SUBCOMMAND_BUDGETS) - {"socket"}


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
    assert len(text.encode("utf-8")) <= 2200, f"top-level help grew to {len(text.encode('utf-8'))} B"
    assert set(subs) == set(SUBCOMMAND_BUDGETS)
    for name in SUBCOMMAND_BUDGETS:
        assert name in text
    assert "--session" in text
    assert "--help-full" not in text
    assert "docs/REFERENCE.md" in text
    assert "docs/claude-headless-host.md" in text
    assert "Managers exit 0 for stopped, still running or handed over" in oc_seat.__doc__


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
    if name in DOC_POINTER_SUBCOMMANDS:
        assert "Docs:" in text and "docs/" in text


def test_main_help_exits_zero_with_concise_output(monkeypatch, capsys):
    monkeypatch.setenv("COLUMNS", "80")
    for argv, budget in ((["--help"], 2200), (["quick", "--help"], SUBCOMMAND_BUDGETS["quick"])):
        with pytest.raises(SystemExit) as raised:
            oc_seat.main(argv)
        assert raised.value.code == 0
        out = capsys.readouterr().out
        assert len(out.encode("utf-8")) <= budget
        assert "docs/REFERENCE.md" in out


def test_docs_hold_moved_seat_prose_and_diagnostics_pointer():
    reference = (ROOT / "docs/REFERENCE.md").read_text(encoding="utf-8")
    host = (ROOT / "docs/claude-headless-host.md").read_text(encoding="utf-8")
    assert "seat info agy-UUID --diagnostics" in reference
    assert "seat info agy-UUID --diagnostics" in host
    assert "## Seat bases, follow-ups and live model preflight" in reference
    for needle in ("packages/seatbases.json", "oc_pack.parse_manifest", "[ap:BQP053]", "record_first_input",
                   "/api/model"):
        assert needle in reference, needle
