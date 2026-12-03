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
