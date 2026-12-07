"""AST ownership guard for Workflowy invocation IDs (`nxi1-UUIDv4`).

Only `scripts/workflowy_invocation.py` may construct `nxi1-` invocation IDs
(`mint_invocation_id` for fresh random v4 keys, `derive_invocation_id` for
deterministic key-derived v4 keys). Every other script under `scripts/**/*.py`
must import from `workflowy_invocation` rather than building `nxi1-` strings
locally, preventing invalid UUID versions (such as v5) from reaching the wire.
"""
from __future__ import annotations

import ast
from pathlib import Path
import uuid

import pytest

import workflowy_invocation as I


HERE = Path(__file__).resolve().parent
OWNER_FILE = "workflowy_invocation.py"
_READ_ONLY_METHODS = frozenset({"startswith", "removeprefix"})


def _is_script_source(path: Path, root: Path = HERE) -> bool:
    rel = path.relative_to(root)
    return (
        not path.name.startswith("test_")
        and path.name != "conftest.py"
        and "tests" not in rel.parts
        and "__pycache__" not in rel.parts
    )


def _docstring_ids(tree: ast.AST) -> set[int]:
    ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = getattr(node, "body", None)
            if (body and isinstance(body[0], ast.Expr)
                    and isinstance(body[0].value, ast.Constant)
                    and isinstance(body[0].value.value, str)):
                ids.add(id(body[0].value))
    return ids


def _parent_map(tree: ast.AST) -> dict[int, ast.AST]:
    parents: dict[int, ast.AST] = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parents[id(child)] = node
    return parents


def _is_read_only_nxi1_literal(const: ast.Constant, parents: dict[int, ast.AST]) -> bool:
    parent = parents.get(id(const))
    if isinstance(parent, ast.Call):
        if (isinstance(parent.func, ast.Attribute) and parent.func.attr in _READ_ONLY_METHODS
                and parent.args and parent.args[0] is const):
            return True
        if (isinstance(parent.func, ast.Attribute) and parent.func.attr == "compile"
                and isinstance(parent.func.value, ast.Name) and parent.func.value.id == "re"
                and parent.args and parent.args[0] is const):
            return True
    return False


def _scan_tree_nxi1_builders(tree: ast.AST) -> list[dict]:
    """Return every expression in `tree` that constructs or carries an `nxi1-` prefix outside read-only checks."""
    docstrings = _docstring_ids(tree)
    parents = _parent_map(tree)
    findings: list[dict] = []
    seen_lines: set[tuple[int, str]] = set()

    def record(lineno: int, kind: str) -> None:
        key = (lineno, kind)
        if key not in seen_lines:
            seen_lines.add(key)
            findings.append({"lineno": lineno, "kind": kind})

    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr):
            if any(isinstance(v, ast.Constant) and isinstance(v.value, str) and "nxi1-" in v.value
                   for v in node.values):
                record(node.lineno, "f-string")
        elif isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Mod)):
            for side in (node.left, node.right):
                if isinstance(side, ast.Constant) and isinstance(side.value, str) and "nxi1-" in side.value:
                    record(node.lineno, "binop")
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if (node.func.attr == "format"
                    and isinstance(node.func.value, ast.Constant)
                    and isinstance(node.func.value.value, str)
                    and "nxi1-" in node.func.value.value):
                record(node.lineno, "format")
            elif node.func.attr == "join" and node.args:
                arg = node.args[0]
                if isinstance(arg, (ast.List, ast.Tuple)):
                    for elt in arg.elts:
                        if (isinstance(elt, ast.Constant) and isinstance(elt.value, str)
                                and elt.value in ("nxi1", "nxi1-")):
                            record(node.lineno, "join")
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and "nxi1-" in node.value:
            if id(node) in docstrings or _is_read_only_nxi1_literal(node, parents):
                continue
            parent = parents.get(id(node))
            if isinstance(parent, (ast.JoinedStr, ast.BinOp)):
                continue
            if isinstance(parent, ast.Attribute) and parent.attr == "format":
                continue
            if isinstance(parent, (ast.List, ast.Tuple)) and isinstance(parents.get(id(parent)), ast.Call):
                call = parents[id(parent)]
                if isinstance(call.func, ast.Attribute) and call.func.attr == "join":
                    continue
            record(node.lineno, "literal")

    return sorted(findings, key=lambda item: (item["lineno"], item["kind"]))


def _discover_nxi1_builders(root: Path = HERE) -> dict[str, list[dict]]:
    discovered: dict[str, list[dict]] = {}
    for path in sorted(root.rglob("*.py")):
        if not _is_script_source(path, root):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        hits = _scan_tree_nxi1_builders(tree)
        if hits:
            discovered[path.relative_to(root).as_posix()] = hits
    return discovered


def test_only_workflowy_invocation_builds_nxi1_ids():
    discovered = _discover_nxi1_builders()
    assert OWNER_FILE in discovered, f"Scanner failed to find the one owner {OWNER_FILE}."
    strays = {rel: hits for rel, hits in discovered.items() if rel != OWNER_FILE}
    assert not strays, f"Scripts build nxi1- invocation IDs outside {OWNER_FILE}: {strays}"


def test_nxi1_scanner_catches_every_construction_shape_and_allows_reads():
    bad_snippets = [
        'return f"nxi1-{uuid.uuid4()}"',
        'return "nxi1-" + str(uuid.uuid5(uuid.NAMESPACE_URL, key))',
        'return "nxi1-{}".format(uuid.uuid4())',
        'return "nxi1-%s" % uuid.uuid4()',
        'return "-".join(["nxi1", str(uuid.uuid4())])',
        'return "".join(["nxi1-", str(uuid.uuid4())])',
        'PREFIX = "nxi1-"\nkey = PREFIX + str(uuid.uuid4())',
    ]
    for snippet in bad_snippets:
        hits = _scan_tree_nxi1_builders(ast.parse(snippet))
        assert hits, f"Scanner missed construction snippet: {snippet}"

    ok_snippet = (
        '"""Docstring mentioning nxi1- prefix."""\n'
        'import re\n'
        'PAT = re.compile(r"nxi1-[0-9a-f-]+")\n'
        'def inspect(key: str):\n'
        '    return key.startswith("nxi1-") and key.removeprefix("nxi1-")\n'
    )
    assert _scan_tree_nxi1_builders(ast.parse(ok_snippet)) == []


def test_derived_and_minted_ids_match_daemon_v4_rule_and_stay_deterministic():
    minted = I.mint_invocation_id()
    assert I.validate_invocation_id(minted) == minted
    assert uuid.UUID(minted[5:]).version == 4 and uuid.UUID(minted[5:]).variant == uuid.RFC_4122

    a1 = I.derive_invocation_id("opencode-companion/u2", "u2:note:PROG01:n-1", "capture")
    a2 = I.derive_invocation_id("opencode-companion/u2", "u2:note:PROG01:n-1", "capture")
    b = I.derive_invocation_id("opencode-companion/u2", "u2:note:PROG01:n-1", "freeze")
    assert a1 == a2 and a1 != b
    for key in (a1, b):
        assert I._ID_RE.fullmatch(key)
        parsed = uuid.UUID(key[5:])
        assert parsed.version == 4 and parsed.variant == uuid.RFC_4122

    # Part boundaries must not collide across tuple splits.
    assert I.derive_invocation_id("a/b", "c") != I.derive_invocation_id("a", "b/c")
    with pytest.raises(ValueError):
        I.derive_invocation_id("")
    with pytest.raises(ValueError):
        I.derive_invocation_id("ns", "")
