"""oc.sh switchboard's imports resolve (Desk ruling DR-20261203-007, [ap:O5MQ9S]).

``oc_switchboard.main`` imports the engine inside the function, so when it named ``ReturnRuleError`` from a module that
never exported it, the CLI broke on main while every test still passed. This test runs every import statement in
``oc_switchboard.py``, ``main``'s own included, exactly as written: the next moved name fails here, not on main.
"""
from __future__ import annotations

import ast
from pathlib import Path

SCRIPT = Path(__file__).with_name("oc_switchboard.py")


def test_every_import_in_oc_switchboard_resolves():
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"), filename=str(SCRIPT))
    failed = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        try:
            exec(compile(ast.Module(body=[node], type_ignores=[]), str(SCRIPT), "exec"), {})
        except ImportError as error:
            failed.append(f"line {node.lineno}: {ast.unparse(node)} → {error}")
    assert not failed, "\n".join(failed)


def test_print_status_caps_watches_drops_return_clock_and_supports_all(capsys):
    import oc_switchboard as sb

    watches = ([{"id": 100, "mode": "deliver", "target": "ses_stage2", "owner": "program:[ap:P1]", "program": "[ap:P1]", "state": "open"}]
               + [{"id": i, "mode": "deliver", "target": f"ses_o{i}", "owner": "manager", "program": f"[ap:P{i:04d}]", "state": "open"} for i in range(1, 20)]
               + [{"id": 50 + i, "mode": "deliver", "target": f"ses_r{i}", "owner": "manager", "program": f"[ap:R{i:04d}]", "state": "rang"} for i in range(5)])
    events = ([{"at": 1700000000 + i, "kind": "timer.fired", "program": None, "subject": "return_clock"} for i in range(30)]
              + [{"at": 1700001000 + i, "kind": "seat.ended", "program": "[ap:P1]", "session": f"ses_e{i}", "phase": "done"} for i in range(25)])
    out_data = {"switch": {"off": False, "why": None, "by": None}, "commitments": [], "watches": watches,
                "events": events, "digest": []}

    sb._print_status(out_data)
    text = capsys.readouterr().out
    assert "Watches (25: 20 open, 5 rang):" in text
    assert "ses_stage2" in text
    assert "+10 more watches (5 open, 5 rang) · --all" in text
    assert "ses_r0" not in text
    assert "return_clock" not in text
    assert "Journal (25 event(s)):" in text
    assert "+5 more earlier journal events · --all" in text
    assert "ses_e24" in text and "ses_e0" not in text

    sb._print_status(out_data, show_all=True)
    all_text = capsys.readouterr().out
    assert "ses_r0" in all_text and "ses_e0" in all_text and "return_clock" not in all_text
    assert "+10 more watches" not in all_text and "+5 more earlier" not in all_text

