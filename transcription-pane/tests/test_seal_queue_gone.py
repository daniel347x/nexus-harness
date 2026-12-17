"""The Seal queue is one of the retired App followers: the module, its writer and its worker are gone.

`seal_queue.py` held the App's own persisted Seal/Unseal/Release/Pause queue in
`prog_records(kind='seal_request')` and `prog_meta('seal_queue_meta')`, drained by a thread whose
idle loop read the App Room Hub's RAM. Every one of those owners is retired: Seal, Unseal and
Reopen call the core's own acts, and a program card's star is a `MarkStore` mark. A surviving
import, the module's own name in the server, or any `seal_request` writer is a leftover, and the
obsolete tests that imported the module must be gone with it.
"""
from __future__ import annotations

import ast
from pathlib import Path
import sys

PANE = Path(__file__).resolve().parents[1]
ROOT = PANE.parent
for _path in (str(PANE), str(ROOT / "scripts")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import server  # noqa: E402  (only its route table and write classes are read)

OBSOLETE_TESTS = ("test_seal_queue.py", "test_seal_scan_revision.py")


def python_files(root):
    return sorted(path for path in root.rglob("*.py") if "__pycache__" not in path.parts)


def imported_modules(path):
    names = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
            names.update(f"{node.module}.{alias.name}" for alias in node.names)
    return names


def test_the_seal_queue_module_and_its_obsolete_tests_are_deleted():
    assert not (PANE / "seal_queue.py").exists(), "transcription-pane/seal_queue.py must be deleted whole"
    for name in OBSOLETE_TESTS:
        assert not (PANE / "tests" / name).exists(), f"transcription-pane/tests/{name} imported the deleted module"


def test_no_app_module_imports_the_deleted_seal_queue():
    offenders = {}
    for path in python_files(PANE):
        names = sorted(name for name in imported_modules(path) if name.split(".")[0] == "seal_queue")
        if names:
            offenders[str(path.relative_to(PANE))] = names
    assert not offenders, f"a surviving module imports the deleted seal_queue: {offenders}"


def test_the_server_never_names_the_seal_queue_or_its_queue_writer():
    source = (PANE / "server.py").read_text()
    for token in ("seal_queue", "SealQueue", "SealScan", "seal_request", "seal_queue_meta"):
        assert token not in source, token
    tree = ast.parse(source)
    names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    attributes = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    assert not (names | attributes) & {"SealQueue", "SealScan", "seal_queue"}


def test_no_app_module_writes_a_seal_request_record():
    offenders = []
    for path in python_files(PANE):
        if path.parts[-2] == "tests":
            continue
        text = path.read_text()
        if "seal_request" in text or "seal_queue_meta" in text:
            offenders.append(str(path.relative_to(PANE)))
    assert not offenders, f"a seal queue writer survives in {offenders}"


def test_program_card_clear_and_restore_are_not_routes():
    for path in ("/api/program-cards/clear", "/api/program-cards/restore", "/api/pane-activity"):
        assert server.write_class(path) is None, path
        assert path not in server.MUTATION_PATHS, path
