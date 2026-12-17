"""Immutable W4-B acceptance, P5: execute the repository's guards on planted violations.

The contract does not name the new scanners. This adapter discovers pure,
path-taking scanners in test_engine_guards by signature, not by a new required
production name. It never substitutes a test-local implementation of a guard.
Each plant starts in a small clean repository, not a production checkout.
"""
from __future__ import annotations

import inspect
from pathlib import Path

import pytest

import test_engine_guards as guards


def registered():
    assert guards.OWNERS.get("prog") == "prog", "W4-B P1 is missing OWNERS['prog']"
    assert {("prog", "msg"), ("prog", "seats"), ("prog", "dk")} <= guards.OUTBOX_WRITES, (
        "W4-B P1 is missing the three declared prog outbox pairs")


@pytest.fixture
def planted_repo(tmp_path):
    root = tmp_path / "repository"
    for relative in ("scripts/engine/prog", "scripts/engine/seats", "scripts/engine/switchboard",
                     "scripts/engine/msg", "scripts/engine/meta", "transcription-pane"):
        (root / relative).mkdir(parents=True)
    for relative in ("scripts/engine/door.py", "scripts/engine/room.py",
                     "scripts/engine/meta/rules.py", "scripts/program_cards.py",
                     "scripts/engine/switchboard/watches.py", "scripts/engine/msg/worker.py"):
        (root / relative).write_text("# A clean static fixture.\n", encoding="utf-8")
    return root


def scan(root, target, monkeypatch):
    """Call real scanners with their declared path arguments and collect only diagnostics.

    Existing guard conventions use repo/root, scripts, engine or path. Optional
    besides exclusions stay at their default. Unsupported helpers are not
    invoked; a missing scanner therefore produces a failing planted test.
    """
    supplied = dict(repo=root, root=root, scripts=root / "scripts", engine=root / "scripts" / "engine",
                    path=target, file_path=target, text=target.read_text(encoding="utf-8"))
    diagnostics = []
    with monkeypatch.context() as patch:
        for name, value in (("REPO", root), ("SCRIPTS", root / "scripts"),
                            ("ENGINE", root / "scripts" / "engine")):
            patch.setattr(guards, name, value)
        for name, function in inspect.getmembers(guards, inspect.isfunction):
            if name.startswith("test_") or function.__module__ != guards.__name__:
                continue
            parameters = inspect.signature(function).parameters
            if not parameters or not any(key in supplied for key in parameters):
                continue
            if any(p.default is inspect.Parameter.empty and p.kind not in (
                    p.VAR_POSITIONAL, p.VAR_KEYWORD) and key not in supplied
                   for key, p in parameters.items()):
                continue
            kwargs = {key: supplied[key] for key, p in parameters.items()
                      if key in supplied and p.kind not in (p.VAR_POSITIONAL, p.VAR_KEYWORD)}
            try:
                result = function(**kwargs)
            except (FileNotFoundError, IsADirectoryError, NotADirectoryError):
                continue  # A scanner for a different named file does not examine this plant.
            if isinstance(result, (list, tuple, set)):
                diagnostics.extend(f"{name}: {item}" for item in result if isinstance(item, str))
    return diagnostics


def plant(root, relative, source):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")
    return path


def bites(root, relative, source, monkeypatch):
    registered()
    path = plant(root, relative, "# A clean static fixture.\n")
    assert scan(root, path, monkeypatch) == []
    path.write_text(source, encoding="utf-8")
    found = scan(root, path, monkeypatch)
    assert found, f"No repository static guard reported the planted violation in {relative}"
    return found


def test_prog_registration_and_literal_outbox_guards(planted_repo):
    registered()
    engine = planted_repo / "scripts" / "engine"
    path = engine / "prog" / "store.py"
    for declaration in ("'prog'", "('prog','msg')", "('prog','seats','msg','dk')"):
        path.write_text(f"def keep(store):\n    with store.write({declaration}):\n        pass\n")
        assert guards.foreign_writes(engine) == []
    for declaration in ("modules", "('msg',)", "('prog','alloc')", "('prog',other)"):
        path.write_text(f"def steal(store):\n    with store.write({declaration}):\n        pass\n")
        assert guards.foreign_writes(engine), declaration
