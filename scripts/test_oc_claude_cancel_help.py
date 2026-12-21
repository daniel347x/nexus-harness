"""Keep native close teaching aligned with its everyday-close owner."""
from __future__ import annotations

import argparse
import ast
from pathlib import Path

import pytest


@pytest.mark.parametrize(
    "surface, teaching",
    [
        ("module", "`cancel` delegates to `oc_seat.park_session` for everyday close"),
        ("command", "park a non-Manager Claude session everyday"),
        ("neon-module", "`close` delegates to `oc_seat.park_session` for everyday close"),
    ],
)
def test_cancel_help_names_everyday_park(surface, teaching):
    """Read the real parser declarations without importing the native host."""
    path = Path(__file__).with_name("oc_agy.py" if surface == "neon-module" else "oc_claude.py")
    tree = ast.parse(path.read_text(encoding="utf-8"))
    description = ast.get_docstring(tree)
    functions = [
        node for node in tree.body
        if isinstance(node, ast.FunctionDef)
        and node.name in {"_add_prose_flag", "build_parser"}
    ]
    namespace = {"argparse": argparse, "__doc__": description}
    exec(compile(ast.Module(body=functions, type_ignores=[]), str(path), "exec"), namespace)
    text = namespace["build_parser"]().format_help() if surface == "command" else description
    text = " ".join(text.split())
    assert teaching in text
