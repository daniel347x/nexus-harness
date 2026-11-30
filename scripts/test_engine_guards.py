"""The engine's guards (spec [ap:D0GOY0] §9), unit 1's part. Each guard is shown to bite on a planted violation, then
to pass on the repository as it is:

1. a module that writes another module's tables fails: at run time (the store's prefix rule) and in the code (engine
   code opens a write or a schema only as its own module);
2. Seats importing Meta or the Switchboard fails;
3. a caller outside ``scripts/engine/`` opening the store's file directly fails.

Unit 2 adds the fourth, Meta importing control code.
"""
from __future__ import annotations

import ast
import os
from pathlib import Path
import shutil

import pytest

from engine.store import Store, StoreError, WriteRefused

SCRIPTS = Path(__file__).resolve().parent
REPO = SCRIPTS.parent
ENGINE = SCRIPTS / "engine"
OWNERS = {"seats": "seats", "meta": "meta", "switchboard": "sb"}   # engine/<package>/ → the module its code writes as
PRUNE = {".git", "node_modules", "__pycache__", ".pytest_cache", ".venv", ".venv-wsl", "venv"}
STORE_FILE = "engine" + ".sqlite3"   # spelled apart, so this guard does not find itself
STORE_PLACE = ("engine.store", "OC_ENGINE_DIR", "opencode-companion/engine")   # where the store's path is found


def python_files(root: Path):
    for folder, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in PRUNE and not d.startswith(".venv")]
        for name in files:
            if name.endswith(".py"):
                yield Path(folder) / name


# ------------------------------------------------------------------ the three guards, each over a tree

def foreign_writes(engine: Path) -> list[str]:
    """Engine code opening ``write("X")`` or ``schema("X…")`` as a module other than its own."""
    found = []
    for path in python_files(engine):
        parts = path.relative_to(engine).parts
        own = "engine" if len(parts) == 1 else OWNERS.get(parts[0], parts[0])
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr in ("write", "schema") and node.args
                    and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)):
                module = node.args[0].value.split(".")[0]
                if module != own:
                    found.append(f"{path.relative_to(engine)}:{node.lineno} {own} code writes as {module!r}")
    return found


def seats_imports_meta_or_switchboard(engine: Path) -> list[str]:
    """Seats' code importing ``engine.meta`` or ``engine.switchboard``, absolutely or relatively."""
    found = []
    for path in python_files(engine / "seats"):
        package = ["engine", *path.relative_to(engine).parts[:-1]]
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                base = package[:len(package) - node.level + 1] if node.level else []
                base = ".".join(base + ([node.module] if node.module else []))
                names = [base] + [f"{base}.{alias.name}" for alias in node.names]
            else:
                continue
            if any(n == m or n.startswith(m + ".") for n in names for m in ("engine.meta", "engine.switchboard")):
                found.append(f"{path.relative_to(engine)}:{node.lineno} imports {', '.join(names)}")
    return found


ALLOWED = {"switchboard": ("engine.store", "engine.door", "engine.seats", "engine.meta", "engine.switchboard")}


def engine_imports_beyond(engine: Path, package: str) -> list[str]:
    """A package's code importing an engine module §9 does not allow it (the Switchboard: the Store, the Door, Seats
    and Meta; never the keeper, which calls each module's step)."""
    found = []
    allowed = ALLOWED[package]
    for path in python_files(engine / package):
        here = ["engine", *path.relative_to(engine).parts[:-1]]
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                base = ".".join((here[:len(here) - node.level + 1] if node.level else []) + ([node.module] if node.module
                                                                                         else []))
                names = [base] if node.module or not node.level else [f"{base}.{a.name}" for a in node.names]
            else:
                continue
            for n in names:
                if (n == "engine" or n.startswith("engine.")) and not any(n == a or n.startswith(a + ".") for a in allowed):
                    found.append(f"{path.relative_to(engine)}:{node.lineno} imports {n}")
    return found


def store_file_openers(repo: Path, engine: Path, *, besides: tuple[Path, ...] = ()) -> list[str]:
    """Python outside the engine that names the store's file, or opens SQLite while naming the store's place."""
    found = []
    for path in python_files(repo):
        if engine in path.parents or path in besides:
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        if STORE_FILE in text:
            found.append(f"{path.relative_to(repo)} names {STORE_FILE}")
        elif "sqlite3.connect" in text and any(place in text for place in STORE_PLACE):
            found.append(f"{path.relative_to(repo)} opens SQLite where the engine's store lives")
    return found


# ------------------------------------------------------------------ planted violations, in a copy of the engine

@pytest.fixture
def planted(tmp_path) -> Path:
    """A throwaway copy of the repository's engine package and a scripts folder beside it."""
    root = tmp_path / "repo"
    shutil.copytree(ENGINE, root / "scripts" / "engine", ignore=shutil.ignore_patterns("__pycache__"))
    return root


def test_a_module_writing_another_modules_tables_fails():
    store = Store.memory()
    store.schema("seats.planted", ["CREATE TABLE seats_planted(v TEXT)"])
    with pytest.raises(WriteRefused, match="module 'meta' may write only meta_\\* tables, not seats_planted"):
        with store.write("meta") as tx:   # the planted violation, at run time
            tx.execute("INSERT INTO seats_planted(v) VALUES ('not yours')")
    with store.write("seats") as tx:
        tx.execute("INSERT INTO seats_planted(v) VALUES ('mine')")
    assert [tuple(r) for r in store.read("SELECT v FROM seats_planted")] == [("mine",)]


def test_engine_code_writes_only_as_its_own_module(planted):
    engine = planted / "scripts" / "engine"
    assert foreign_writes(engine) == []
    (engine / "seats" / "planted.py").write_text(
        "def steal(store):\n    with store.write('meta') as tx:\n        tx.execute('INSERT INTO meta_x VALUES (1)')\n",
        encoding="utf-8")
    (engine / "planted_keeper.py").write_text("def migrate(store):\n    store.schema('seats.keeper', [])\n",
                                              encoding="utf-8")
    assert sorted(foreign_writes(engine)) == ["planted_keeper.py:2 engine code writes as 'seats'",
                                              "seats/planted.py:2 seats code writes as 'meta'"]
    assert foreign_writes(ENGINE) == []   # the repository as it is


@pytest.mark.parametrize("line", ["import engine.meta", "from engine.switchboard import rules",
                                  "from ..meta import session", "from .. import switchboard",
                                  "from engine import meta"])
def test_seats_never_imports_meta_or_the_switchboard(planted, line):
    engine = planted / "scripts" / "engine"
    assert seats_imports_meta_or_switchboard(engine) == []
    (engine / "seats" / "planted.py").write_text(f"{line}\n", encoding="utf-8")
    assert [v.split(" imports ")[0] for v in seats_imports_meta_or_switchboard(engine)] == ["seats/planted.py:1"]
    assert seats_imports_meta_or_switchboard(ENGINE) == []   # the repository as it is


def test_no_caller_outside_the_engine_opens_the_store_file(planted):
    scripts = planted / "scripts"
    engine = scripts / "engine"
    assert store_file_openers(planted, engine) == []
    (scripts / "oc_planted.py").write_text(f"import sqlite3\nDB = sqlite3.connect('/x/{STORE_FILE}')\n",
                                           encoding="utf-8")
    (scripts / "oc_planted_too.py").write_text(
        "import sqlite3\nfrom engine.store import default_path\ndb = sqlite3.connect(default_path())\n",
        encoding="utf-8")
    assert sorted(store_file_openers(planted, engine)) == [
        "scripts/oc_planted.py names " + STORE_FILE,
        "scripts/oc_planted_too.py opens SQLite where the engine's store lives"]
    assert store_file_openers(REPO, ENGINE, besides=(Path(__file__).resolve(),)) == []   # the repository as it is


def test_the_switchboard_writes_only_sb_tables(planted):
    store = Store.memory()
    with pytest.raises(WriteRefused, match="module 'sb' may write only sb_\\* tables, not seats_items"):
        with store.write("sb") as tx:   # the planted violation, at run time
            tx.execute("CREATE TABLE seats_items(v TEXT)")
    engine = planted / "scripts" / "engine"
    assert foreign_writes(engine) == []
    (engine / "switchboard" / "planted.py").write_text(
        "def steal(store):\n    with store.write('seats') as tx:\n        tx.execute('DELETE FROM seats_items')\n",
        encoding="utf-8")
    assert foreign_writes(engine) == ["switchboard/planted.py:2 sb code writes as 'seats'"]
    with pytest.raises(StoreError, match="not an event kind"):   # the journal's closed list (P7)
        store.event("sb", "seat.wondered")
    assert foreign_writes(ENGINE) == []   # the repository as it is


@pytest.mark.parametrize("line", ["from ..keeper import Keeper", "import engine.keeper", "from engine import keeper"])
def test_the_switchboard_imports_only_what_section_9_allows(planted, line):
    engine = planted / "scripts" / "engine"
    assert engine_imports_beyond(engine, "switchboard") == []
    (engine / "switchboard" / "planted.py").write_text(f"{line}\n", encoding="utf-8")
    assert [v.split(" imports ")[0] for v in engine_imports_beyond(engine, "switchboard")] == ["switchboard/planted.py:1"]
    assert engine_imports_beyond(ENGINE, "switchboard") == []   # the repository as it is
