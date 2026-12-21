"""Keep the self-fork source pointer attached to its actual entry point."""
from __future__ import annotations

import ast
from pathlib import Path


def test_opencode_self_fork_beacon_precedes_its_entry_point():
    path = Path(__file__).with_name("oc_seat.py")
    text = path.read_text(encoding="utf-8")
    functions = [node for node in ast.parse(text).body if isinstance(node, ast.FunctionDef)]
    index = next(i for i, node in enumerate(functions) if node.name == "_run_opencode_self_fork")
    previous, target = functions[index - 1], functions[index]
    prefix = "\n".join(text.splitlines()[previous.end_lineno:target.lineno - 1])
    assert "id=oc-seat@_run_opencode_self_fork," in prefix
    assert "four-step OpenCode self-fork" in prefix


def test_native_fork_description_names_the_current_role_boundary():
    path = Path(__file__).parent / "claude_headless" / "launch.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    target = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "build_launch")
    description = " ".join(ast.get_docstring(target).split())
    assert "A Manager base is forked only into a non-Manager role" in description
    assert "Host.fork_base" not in description
