"""The engine's guards (spec [ap:D0GOY0] §9), unit 1's part. Each guard is shown to bite on a planted violation, then
to pass on the repository as it is:

1. a module that writes another module's tables fails: at run time (the store's prefix rule) and in the code (engine
   code opens a write or a schema only as its own module);
2. Seats importing Meta or the Switchboard fails;
3. a caller outside ``scripts/engine/`` opening the store's file directly fails.

Unit 2's Meta (spec [ap:VXED27] §9) adds four more, each planted and shown to bite:

4. Meta importing control code (the Switchboard, the Door, the keeper, Seats, or a module that sends, starts or
   stops a session; ``oc_seat`` only for its reads);
5. Meta writing Workflowy (a write verb called, or a writer named, from ``engine/meta/``);
6. Meta writing anything but ``meta_*`` tables and Meta's journal kinds (refused at run time, and the code scan of 1);
7. a file outside ``engine/meta/`` naming a ``meta_*`` table (the index is read only through the five questions).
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


# ------------------------------------------------------------------ Meta's guards (spec VXED27 §9)

META_BANNED = ("engine.switchboard", "engine.door", "engine.keeper", "engine.seats", "oc_steer", "oc_launch",
               "oc_quick", "oc_relay", "oc_ask", "oc_seal", "oc_standing", "oc_inbox_agent", "oc_allocator_agent",
               "oc_timer", "oc_manager_fork", "oc_doorbell", "oc_send", "oc_pack")
# oc_seat: its reads only, never a start path; a turn end only through the one call, seat_turn.turn_end (R10 [ap:AFOLBN])
META_READS = {"oc_seat": {"socket_rows", "title_role"}, "seat_turn": {"turn_end"}}
WRITE_VERBS = {"edit", "etch", "capture", "point.capture", "append_note", "prepend_note", "move", "delete", "complete",
               "uncomplete", "freeze", "unfreeze", "prompt", "send", "steer", "launch", "follow_up", "close",
               "interrupt", "resume", "fork", "start", "stop", "archive", "forget", "tag.batch", "add", "remove"}
WRITERS_BY_NAME = {"record_steer", "WorkflowyHTTP", "edit_note", "write_note", "oc_prompt", "oc_create_session",
                   "oc_delete", "oc_fork", "oc_interrupt"}
META_TABLES = ("meta_cursors", "meta_sessions", "meta_programs", "meta_legs", "meta_tenures")


def meta_imports_control(engine: Path) -> list[str]:
    """Meta's code importing a module that acts (absolute or relative), or ``oc_seat`` beyond its reads."""
    found = []
    for path in python_files(engine / "meta"):
        here = ["engine", *path.relative_to(engine).parts[:-1]]
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                pairs = [(alias.name, None) for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                base = ".".join((here[:len(here) - node.level + 1] if node.level else []) + ([node.module] if node.module
                                                                                         else []))
                pairs = [(base, alias.name) for alias in node.names] + [(f"{base}.{a.name}", None) for a in node.names]
            else:
                continue
            for module, name in pairs:
                bad = any(module == b or module.startswith(b + ".") for b in META_BANNED)
                if module in META_READS and name is not None and name not in META_READS[module]:
                    bad = True
                if module in META_READS and name is None and not isinstance(node, ast.ImportFrom):
                    bad = True
                if bad:
                    found.append(f"{path.relative_to(engine)}:{node.lineno} imports {module}"
                                 + (f".{name}" if name else ""))
    return sorted(set(found))


def meta_writes_workflowy(engine: Path) -> list[str]:
    """A write verb called (``wf.call("node", "edit", …)``, ``host("prompt", …)``) or a writer named in Meta's code."""
    found = []
    for path in python_files(engine / "meta"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            caller = (isinstance(node, ast.Call) and (isinstance(node.func, ast.Call)   # self._host()("prompt", …)
                      or (isinstance(node.func, ast.Attribute) and node.func.attr == "call")   # wf.call("node", "edit")
                      or (isinstance(node.func, ast.Name) and node.func.id in ("call", "host"))))
            if caller:
                verbs = [a.value for a in node.args[:2] if isinstance(a, ast.Constant) and isinstance(a.value, str)]
                if any(v in WRITE_VERBS for v in verbs):
                    found.append(f"{path.relative_to(engine)}:{node.lineno} calls the write verb "
                                 f"{next(v for v in verbs if v in WRITE_VERBS)!r}")
            names = ([a.name for a in node.names] if isinstance(node, (ast.Import, ast.ImportFrom)) else
                     [node.attr] if isinstance(node, ast.Attribute) else [node.id] if isinstance(node, ast.Name) else [])
            name = next((n for n in names if n in WRITERS_BY_NAME), None)
            if name in WRITERS_BY_NAME:
                found.append(f"{path.relative_to(engine)}:{node.lineno} names the writer {name}")
    return sorted(set(found))


def meta_tables_outside(repo: Path, engine: Path, *, besides: tuple[Path, ...] = ()) -> list[str]:
    found = []
    for path in python_files(repo):
        if (engine / "meta") in path.parents or path in besides:
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        for table in META_TABLES:
            if table in text:
                found.append(f"{path.relative_to(repo)} names {table}")
                break
    return found


@pytest.mark.parametrize("line", ["from ..switchboard import watches", "import engine.door", "from ..keeper import Keeper",
                                  "from ..seats import Seats", "import oc_steer", "from oc_seat import start_quick",
                                  "import oc_seat", "from oc_launch import compose_ignition",
                                  "from oc_seat import wait_phase", "from oc_seat import outcome_of",
                                  "import seat_turn", "from seat_turn import TurnEnd"])
def test_meta_imports_no_control_code(planted, line):
    engine = planted / "scripts" / "engine"
    assert meta_imports_control(engine) == []
    (engine / "meta" / "planted.py").write_text(f"{line}\n", encoding="utf-8")
    assert [v.split(" imports ")[0] for v in meta_imports_control(engine)][:1] == ["meta/planted.py:1"]
    assert meta_imports_control(ENGINE) == []   # the repository as it is


@pytest.mark.parametrize("code", ["async def f(wf):\n    await wf.call('node', 'edit', {})\n",
                                  "def f(host):\n    host.call('prompt', execution_id='x')\n",
                                  "def f(call):\n    call('point.capture', parent='x')\n",
                                  "from oc_common import WorkflowyHTTP\n",
                                  "def f():\n    import oc_steer\n    oc_steer.record_steer()\n"])
def test_meta_never_writes_workflowy_or_a_session(planted, code):
    engine = planted / "scripts" / "engine"
    assert meta_writes_workflowy(engine) == []
    (engine / "meta" / "planted.py").write_text(code, encoding="utf-8")
    assert meta_writes_workflowy(engine) and meta_writes_workflowy(engine)[0].startswith("meta/planted.py:")
    assert meta_writes_workflowy(ENGINE) == []   # the repository as it is


def test_meta_writes_only_meta_tables_and_its_own_journal_kinds(planted):
    store = Store.memory()
    store.schema("sb.planted", ["CREATE TABLE sb_planted(v TEXT)"])
    with pytest.raises(WriteRefused, match="module 'meta' may write only meta_\\* tables, not sb_planted"):
        with store.write("meta") as tx:
            tx.execute("INSERT INTO sb_planted(v) VALUES ('not yours')")
    with pytest.raises(WriteRefused, match="socket.landed is recorded by sb, never by meta"):
        store.event("meta", "socket.landed")                       # a Switchboard verdict, never Meta's
    with pytest.raises(WriteRefused, match="seat.started is recorded by meta, never by sb"):
        store.event("sb", "seat.started")                           # Meta's observation, never the Switchboard's
    with pytest.raises(WriteRefused, match="steer.arrived is recorded by meta, never by sb"):
        store.event("sb", "steer.arrived")                          # Meta's alone since S0: the watches read it (§19)
    assert store.event("meta", "seat.started") > 0 and store.event("meta", "steer.arrived") > 0
    engine = planted / "scripts" / "engine"
    (engine / "meta" / "planted.py").write_text(
        "def steal(store):\n    with store.write('sb') as tx:\n        tx.execute('DELETE FROM sb_watches')\n",
        encoding="utf-8")
    assert foreign_writes(engine) == ["meta/planted.py:2 meta code writes as 'sb'"]
    assert foreign_writes(ENGINE) == []   # the repository as it is


def test_no_file_outside_meta_names_a_meta_table(planted):
    scripts = planted / "scripts"
    engine = scripts / "engine"
    assert meta_tables_outside(planted, engine) == []
    (scripts / "oc_planted.py").write_text("ROWS = 'SELECT * FROM meta_sessions'\n", encoding="utf-8")
    (engine / "switchboard" / "planted.py").write_text("SQL = 'SELECT program FROM meta_programs'\n", encoding="utf-8")
    assert sorted(meta_tables_outside(planted, engine)) == ["scripts/engine/switchboard/planted.py names meta_programs",
                                                            "scripts/oc_planted.py names meta_sessions"]
    assert meta_tables_outside(REPO, ENGINE, besides=(Path(__file__).resolve(),)) == []   # the repository as it is


# ------------------------------------------------------------------ R1 of the LOCK [ap:9KTKSP]: the Door's hook

def door_imports_switchboard_or_meta(engine: Path) -> list[str]:
    """``engine/door.py`` importing anything of ``engine.switchboard`` or ``engine.meta`` (R1: the Door takes the
    digest as an injected message hook, installed by the keeper; it never imports the module above it)."""
    import re
    found = []
    for node in ast.walk(ast.parse((engine / "door.py").read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = ("engine." if node.level else "") + (node.module or "")
            names = [base] + [f"{base}.{alias.name}" for alias in node.names]
        else:
            continue
        if any(re.search(r"(?:^|\.)(?:switchboard|meta)(?:\.|$)", n) for n in names):
            found.append(f"door.py:{node.lineno} imports {names[0]}")
    return found


@pytest.mark.parametrize("line", ["from .switchboard import digest", "from .meta import Meta",
                                  "import engine.switchboard.digest", "from engine import meta"])
def test_r1_the_door_never_imports_the_switchboard_or_meta(planted, line):
    engine = planted / "scripts" / "engine"
    assert door_imports_switchboard_or_meta(engine) == []          # the repository as it is
    door = engine / "door.py"
    door.write_text(door.read_text(encoding="utf-8") + f"\n{line}\n", encoding="utf-8")   # the planted violation
    assert door_imports_switchboard_or_meta(engine) and door_imports_switchboard_or_meta(engine)[0].startswith(
        "door.py:")
