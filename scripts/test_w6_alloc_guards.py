"""Independent W6-Alloc C23 AST and import-graph acceptance guards.

This scanner is test-owned. It imports no production scanner or allowlist and
executes no production modules. Planted programs start clean, then introduce
one prohibited route/pattern; finding an unrelated baseline violation cannot
make a negative test pass. Diagnostic prose and unrelated subsystems' state
files are not allocator authority and are deliberately not banned.
"""
from __future__ import annotations

import ast
from dataclasses import dataclass
import json
from pathlib import Path
import re

import pytest

ROOT = Path(__file__).resolve().parents[1]
MIGRATOR = "engine/alloc/migrate.py"
ROUTES = {
    "oc_room.py": "Explicit allocator CLI",
    "oc_allocator_queue.py": "Queue and caller-preserving lifecycle adapter",
    "oc_allocator_statements.py": "Queue and ladder statement edits",
    "oc_posture.py": "Posture inputs and first-spend spike recording",
    "oc_seat_posture.py": "Ordinary start-side ladders and closures",
    "oc_allocator_compile.py": "Typed compiler inputs",
    "oc_allocator_price.py": "Pure prices and optional normalized price persistence",
    "oc_allocator_plan.py": "Closed solver references",
    "oc_allocator_demand.py": "Typed price and demand joins",
    "oc_allocator_replay.py": "Replay over retained evidence",
    "allocator_status.py": "Typed pool and program status",
    "allocator_telemetry.py": "Usage evidence and artifact lookup",
    "allocator_stability/oracle.py": "Typed stability oracle",
    "allocator_stability/run.py": "Artifact-backed stability runner",
    "oc_allocator_loop.py": "Acting look, checkpoint, external effects and undo",
    "allocator_actuation.py": "Atomic acting-steer compatibility adapter",
    "oc_allocator_cockpit.py": "Single-generation report presenter",
    "claude_crunch.py": "Boom-only overlay reader",
    "oc_meta.py": "Meta ladder presenter",
    "oc_view_research.py": "Boom ladder consumer",
    "engine/room.py": "Read-only allocator questions",
    "engine/keeper.py": "Startup, reconcile, retention and detached reclaim",
    "engine/seats/policy.py": "Critical-program input",
    "engine/switchboard/admission.py": "Queue, hold and ladder admission",
    "oc_launch.py": "Non-steer policy seed and queue lifecycle",
    "oc_quick.py": "Unchanged queue lifecycle caller",
    "oc_seal.py": "Unchanged queue lifecycle caller",
    "oc_steer.py": "Non-policy prose and unchanged queue lifecycle caller",
    "program_cards.py": "Unchanged detached card-done removal caller",
    "oc_allocator.py": "Preserved H04-owned allocator entry",
    "oc_allocator_agent.py": "Preserved standing-seat shim",
}
WRITER_METHODS = {
    "commit_directive_and_notify", "set_policy_and_notify", "set_policy", "record_look",
    "commit_look_checkpoint", "begin_external_actuation", "attach_external_child",
    "finish_external_actuation", "resolve_external_actuation", "reconcile_step", "prune_step",
    "reclaim_artifacts", "mark_spike_started", "record_price_run", "register_artifact",
}
PARSER_NAMES = {"parse_queue", "queue_fence", "hold_comments", "_read_ladders_block"}
LEGACY_FILES = {"actions.sqlite3", "state.json", "statements.json", "settings.json"}
FILE_IO = {"open", "read_text", "read_bytes", "write_text", "write_bytes", "load", "dump",
           "connect", "read_json", "atomic_json"}
INSPECTIONS = {"startswith", "endswith", "rsplit", "split", "index", "find", "removesuffix"}
UNAMBIGUOUS_WRITES = WRITER_METHODS - {"set_policy", "record_look", "reconcile_step", "prune_step"}
STEADY_READERS = {"oc_posture.py", "oc_seat_posture.py", "oc_allocator_loop.py", "oc_allocator_cockpit.py",
                  "engine/seats/policy.py", "engine/switchboard/admission.py"}
WRITE_SQL = re.compile(
    r"\b(?:INSERT\s+(?:OR\s+\w+\s+)?INTO|REPLACE\s+INTO|UPDATE|DELETE\s+FROM|"
    r"CREATE\s+(?:UNIQUE\s+)?(?:TABLE|INDEX|TRIGGER|VIEW)(?:\s+IF\s+NOT\s+EXISTS)?)\s+[\"`[]?(?:\w+\.)?alloc_\w+",
    re.I,
)


@dataclass(frozen=True, order=True)
class Finding:
    code: str
    path: str
    line: int


def dotted(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return dotted(node.value) + "." + node.attr
    return ""


def constants(node, assignments, seen=frozenset()):
    """Small local value flow: aliases, path composition and literal SQL."""
    if node is None:
        return set()
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return {node.value}
    if isinstance(node, ast.Name) and node.id in assignments and node.id not in seen:
        return constants(assignments[node.id], assignments, seen | {node.id})
    if isinstance(node, ast.JoinedStr):
        return {"".join(v.value if isinstance(v, ast.Constant) and isinstance(v.value, str) else " "
                        for v in node.values)}
    if isinstance(node, ast.BinOp):
        left, right = constants(node.left, assignments, seen), constants(node.right, assignments, seen)
        joined = {a + b for a in left for b in right}
        return left | right | joined
    if isinstance(node, ast.Call):
        parts = set()
        if isinstance(node.func, ast.Attribute):
            parts |= constants(node.func.value, assignments, seen)
        for arg in node.args:
            parts |= constants(arg, assignments, seen)
        return parts
    return set()


def allocator_path(path):
    name = Path(path).name
    return (path in ROUTES or path.startswith("engine/alloc/") or
            name.startswith(("oc_allocator", "allocator_")) or path.startswith("allocator_stability/"))


def solver_label_names(scope):
    """Track names obtained from LP labels, not unrelated ladder-name locals."""
    tainted = set()
    def label(node):
        return any(isinstance(n, ast.Attribute) and n.attr in {"name", "names"} or
                   isinstance(n, ast.Name) and n.id in tainted for n in ast.walk(node))
    for _ in range(3):
        for node in ast.walk(scope):
            if isinstance(node, (ast.For, ast.comprehension)) and label(node.iter):
                target = node.target
                # enumerate(model.names) gives (index, label), not two labels.
                if isinstance(target, (ast.Tuple, ast.List)):
                    target = target.elts[-1]
                tainted.update(n.id for n in ast.walk(target) if isinstance(n, ast.Name))
            if isinstance(node, ast.Assign) and label(node.value):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        tainted.add(target.id)
    return tainted


def imports(tree, path, available):
    module = path.removesuffix(".py").replace("/", ".").removesuffix(".__init__")
    package = module.split(".")[:-1] if not path.endswith("/__init__.py") else module.split(".")
    edges, aliases = set(), {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for item in node.names:
                aliases[item.asname or item.name.split(".")[0]] = item.name
                edges.add(item.name)
        elif isinstance(node, ast.ImportFrom):
            prefix = ".".join(package[:len(package)-node.level+1]) if node.level else ""
            target = ".".join(x for x in (prefix, node.module or "") if x)
            edges.add(target)
            for item in node.names:
                full = target + "." + item.name if target else item.name
                aliases[item.asname or item.name] = full
                if full in available:
                    edges.add(full)
        elif isinstance(node, ast.Call) and dotted(node.func).endswith("import_module"):
            if node.args and isinstance(node.args[0], ast.Constant):
                edges.add(str(node.args[0].value))
    return edges & available, aliases


def scan(sources, crunch=None):
    """sources maps scripts-relative paths to source bytes; return facts and graph."""
    trees = {p: ast.parse(text, filename=p) for p, text in sources.items()}
    module_paths = {p.removesuffix(".py").replace("/", ".").removesuffix(".__init__"): p for p in trees}
    graph, findings = {}, set()
    for path, tree in trees.items():
        edges, aliases = imports(tree, path, set(module_paths))
        graph[path] = {module_paths[e] for e in edges}
        assignments = {}
        for node in ast.walk(tree):
            if isinstance(node, (ast.Assign, ast.AnnAssign)):
                for target in (node.targets if isinstance(node, ast.Assign) else [node.target]):
                    if isinstance(target, ast.Name):
                        assignments[target.id] = node.value
        def resolved(name):
            first, dot, rest = name.partition(".")
            return aliases.get(first, first) + (dot + rest if dot else "")
        owners = {}
        for scope in ast.walk(tree):
            if isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for member in ast.walk(scope):
                    owners[member] = scope
        label_scopes = {scope: solver_label_names(scope) for scope in set(owners.values())}
        allocator_instances = {
            name for name, value in assignments.items() if isinstance(value, ast.Call) and
            resolved(dotted(value.func)).startswith("engine.alloc.Allocator")}
        def add(code, node):
            findings.add(Finding(code, path, node.lineno))
        migration = path == MIGRATOR
        alloc = allocator_path(path)
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if node.name == "parse_steer":
                    add("prose inverse", node)
                if not migration and node.name in PARSER_NAMES and alloc:
                    add("legacy parser", node)
                if path == "oc_allocator_cockpit.py" and node.name in {"_attention", "_note_lines"}:
                    add("cockpit reparse", node)
                if (path == "engine/alloc/store.py" and node.name == "set_policy_and_notify" or
                        path == "oc_allocator_loop.py" and node.name == "undo"):
                    calls = [resolved(dotted(n.func)) for n in ast.walk(node) if isinstance(n, ast.Call)]
                    if not any(n.endswith(".commit_directive_and_notify") or n == "commit_directive_and_notify"
                               for n in calls):
                        add("atomic route bypass", node)
            if isinstance(node, ast.Call):
                raw = dotted(node.func)
                name = resolved(raw)
                leaf = name.split(".")[-1]
                args = set().union(*(constants(a, assignments) for a in node.args)) if node.args else set()
                if leaf == "parse_steer":
                    add("prose inverse", node)
                if path in STEADY_READERS and leaf in {"import_w6", "import_legacy"}:
                    add("steady migration fallback", node)
                if not migration and (leaf in PARSER_NAMES or leaf == "extract_yaml_block" and "seat_ladders" in args):
                    add("legacy parser", node)
                if not migration and alloc and leaf in FILE_IO:
                    values = args
                    if isinstance(node.func, ast.Attribute):
                        values |= constants(node.func.value, assignments)
                    if any(Path(v).name in LEGACY_FILES for v in values):
                        add("legacy authority file", node)
                if not migration and alloc and leaf in {"with_suffix", "with_name"} and ".problem.json" in args:
                    add("sibling inference", node)
                if not migration and alloc and leaf == "rsplit" and "|" in args:
                    add("packed solver key", node)
                if alloc and not migration and path != "engine/alloc/models.py":
                    if leaf in {"endswith", "rstrip"} and "%" in args:
                        add("string cap", node)
                    if (Path(path).name.startswith(("oc_allocator", "allocator_")) and
                            leaf in {"fullmatch", "match", "search", "compile"} and any(
                            "([hd])" in a and "\\d+" in a or "([dh])" in a and "\\d+" in a for a in args)):
                        add("string lookback", node)
                if path == "oc_allocator_plan.py":
                    inspected = node.func.value if isinstance(node.func, ast.Attribute) else None
                    text = ast.unparse(inspected) if inspected is not None else ""
                    if leaf in INSPECTIONS and (".name" in text or
                            isinstance(inspected, ast.Name) and
                            inspected.id in label_scopes.get(owners.get(node), set())):
                        add("solver label inspection", node)
                if any("json_extract" in a.lower() and "alloc_" in a.lower() for a in args):
                    add("SQL JSON selection", node)
                if not path.startswith("engine/alloc/"):
                    if leaf in {"execute", "executemany", "executescript"} and any(WRITE_SQL.search(a) for a in args):
                        add("foreign allocator writer", node)
                    if leaf == "write" and "alloc" in args:
                        add("foreign allocator writer", node)
                    receiver = raw.partition(".")[0]
                    allocator_call = (leaf in UNAMBIGUOUS_WRITES or
                                      name.startswith("engine.alloc.") or receiver in allocator_instances or
                                      receiver in {"writer", "allocator", "alloc"})
                    if leaf in WRITER_METHODS and allocator_call and path not in ROUTES:
                        add("unregistered allocator route", node)
                if path == "oc_allocator_loop.py" and leaf == "write_policy":
                    # Undo currently lives inside main, not a top-level undo().
                    parents = [n for n in ast.walk(tree) if isinstance(n, ast.If) and node in list(ast.walk(n))]
                    if any("undo" in ast.unparse(n.test) for n in parents):
                        add("atomic route bypass", node)
            if path == "oc_allocator_plan.py" and isinstance(node, ast.Compare):
                expr = ast.unparse(node)
                if ".name" in expr or any(isinstance(n, ast.Name) and
                                         n.id in label_scopes.get(owners.get(node), set())
                                         for n in ast.walk(node)):
                    add("solver label inspection", node)
    if crunch is not None and "seat_ladders" in json.loads(crunch):
        findings.add(Finding("deprecated crunch authority", "config/claude-crunch.json", 1))
    return sorted(findings), graph


def production_sources():
    scripts = ROOT / "scripts"
    return {p.relative_to(scripts).as_posix(): p.read_text(encoding="utf-8")
            for p in scripts.rglob("*.py")
            if not p.name.startswith(("test_", "conftest")) and not p.name.endswith("_test.py")
            and not any(part in {"fixtures", "__pycache__", ".venv", "tests"} for part in p.relative_to(scripts).parts)}


def reachable(graph, roots):
    found, pending = set(), list(roots)
    while pending:
        path = pending.pop()
        if path in found:
            continue
        found.add(path)
        pending.extend(graph.get(path, ()))
    return found


def test_production_has_no_C23_pattern_or_unregistered_allocator_writer():
    sources = production_sources()
    crunch_path = ROOT / "config" / "claude-crunch.json"
    findings, graph = scan(sources, crunch_path.read_text() if crunch_path.exists() else None)
    assert not findings, "\n".join(f"{f.path}:{f.line}: {f.code}" for f in findings)


def test_independent_route_manifest_covers_every_declared_production_boundary():
    sources = production_sources()
    findings, graph = scan(sources)
    assert set(ROUTES) <= set(sources)
    # The graph is independently derived, not a production route registry read.
    closure = reachable(graph, ROUTES)
    assert "engine/alloc/store.py" in closure
    assert "engine/room.py" in closure
    # Deferred CLI imports are graph edges too. Do not call a lazy public
    # re-export a steady-state parser execution merely because it is reachable.
    assert not [f for f in findings if f.code == "steady migration fallback"]
    assert not [f for f in findings if f.code in {
        "foreign allocator writer", "unregistered allocator route", "atomic route bypass"}]


PLANTED = [
    ("oc_allocator_loop.py", "def parse_steer(text):\n    return text\n", "prose inverse"),
    ("oc_allocator_loop.py", "import sqlite3\nsqlite3.connect('actions.sqlite3')\n", "legacy authority file"),
    ("oc_allocator_loop.py", "from pathlib import Path\nSTATE=Path('state.json')\nSTATE.read_text()\n",
     "legacy authority file"),
    ("oc_allocator_statements.py", "open('statements.json').read()\n", "legacy authority file"),
    ("oc_allocator_statements.py", "open('settings.json','w')\n", "legacy authority file"),
    ("engine/seats/policy.py", "from oc_posture import parse_queue as decode\ndecode(note)\n", "legacy parser"),
    ("oc_posture.py", "queue_fence(note)\n", "legacy parser"),
    ("oc_posture.py", "hold_comments(note)\n", "legacy parser"),
    ("oc_seat_posture.py", "extract_yaml_block(note, 'seat_ladders')\n", "legacy parser"),
    ("oc_allocator_price.py", "key.rsplit('|', 1)\n", "packed solver key"),
    ("oc_allocator_plan.py", "row.name.startswith('remaining seat cap|')\n", "solver label inspection"),
    ("oc_allocator_plan.py", "'|window|' in risk.name\n", "solver label inspection"),
    ("oc_allocator_plan.py", "model.names.index('active|0')\n", "solver label inspection"),
    ("oc_allocator_cockpit.py", "path.with_suffix('.problem.json').read_text()\n", "sibling inference"),
    ("oc_allocator_price.py", "cap.endswith('%')\n", "string cap"),
    ("oc_allocator_plan.py", "cap.rstrip('%')\n", "string cap"),
    ("allocator_status.py", "import re\nre.fullmatch(r'([hd])(\\d+)', value)\n", "string lookback"),
    ("oc_allocator_cockpit.py", "def _attention(notices):\n    return notices\n", "cockpit reparse"),
    ("oc_allocator_cockpit.py", "def _note_lines(notices):\n    return notices\n", "cockpit reparse"),
    ("engine/alloc/store.py", "tx.execute(\"SELECT json_extract(detail_json,'$.x') FROM alloc_notices\")\n",
     "SQL JSON selection"),
    ("new_side_door.py", "tx.execute('UPDATE alloc_queue SET state=?', ('active',))\n", "foreign allocator writer"),
    ("new_side_door.py", "store.write('alloc')\n", "foreign allocator writer"),
    ("new_side_door.py", "writer.commit_look_checkpoint(look_id='lost')\n", "unregistered allocator route"),
    ("oc_posture.py", "import_w6(store, dry_run=False)\n", "steady migration fallback"),
    ("engine/alloc/store.py", "def set_policy_and_notify(self):\n    return self.set_policy()\n",
     "atomic route bypass"),
    ("oc_allocator_loop.py", "def main(args):\n    if args.verb == 'undo':\n        write_policy(program, change)\n",
     "atomic route bypass"),
]


@pytest.mark.parametrize("path,source,code", PLANTED, ids=[f"{code}: {i}" for i, (_, _, code) in enumerate(PLANTED)])
def test_planted_violation_is_rejected_from_a_clean_temporary_program(tmp_path, path, source, code):
    root = tmp_path / "scripts"
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("pass\n")
    sources = {path: target.read_text()}
    assert scan(sources, "{}")[0] == []
    target.write_text(source)
    sources[path] = target.read_text()
    found = scan(sources, "{}")[0]
    assert any(f.code == code and f.path == path for f in found), found


def test_planted_deprecated_crunch_key_is_rejected_without_extra_switch_restrictions():
    assert scan({}, '{"desk_reports_auto":false,"future_switch":true}')[0] == []
    assert scan({}, '{"seat_ladders":{}}')[0] == [
        Finding("deprecated crunch authority", "config/claude-crunch.json", 1)]


def test_transitive_import_alias_side_door_is_discovered_independently(tmp_path):
    sources = {
        "oc_allocator_loop.py": "from bridge import apply as invoke\ninvoke()\n",
        "bridge.py": "from private_route import apply\n",
        "private_route.py": "def apply():\n    tx.execute('DELETE FROM alloc_directives')\n",
    }
    found, graph = scan(sources)
    assert "private_route.py" in reachable(graph, {"oc_allocator_loop.py"})
    assert Finding("foreign allocator writer", "private_route.py", 2) in found
    sources["private_route.py"] = "def apply():\n    return room.allocator_queue()\n"
    assert scan(sources)[0] == []


def test_one_time_import_and_one_way_debug_prose_are_not_falsely_banned():
    sources = {
        MIGRATOR: "import sqlite3\nfrom pathlib import Path\nsqlite3.connect('actions.sqlite3')\n"
                  "Path('state.json').read_text()\nparse_queue(note)\npath.with_suffix('.problem.json')\n",
        "oc_allocator_plan.py": "def diagnostic(row):\n    return {'name': row.name}\n",
        "unrelated_subsystem.py": "from pathlib import Path\nPath('state.json').read_text()\n",
        "engine/meta/index.py": "def prune(store):\n    return prune_step(store)\n",
        "oc_meta.py": "import re\nre.fullmatch(r'(\\d+)\\s*([dh])', value)\n",
        "engine/alloc/store.py": "def set_policy_and_notify(self):\n"
                                "    return self.commit_directive_and_notify()\n",
    }
    assert scan(sources)[0] == []
