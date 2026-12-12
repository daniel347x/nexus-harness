"""C23 production-source guards for all ten W7 negative postconditions.

Each numbered predicate has both a planted violation under tmp_path and a
checkout-local live assertion. A worktree run must inspect its own production
bytes, not an unrelated primary checkout or published runtime snapshot.
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
ARCHIVING = (
    "oc_archive.py", "oc_archive_inventory.py", "oc_archive_cut.py", "oc_archive_sealed.py",
    "oc_carry_forward.py", "oc_freeze.py", "oc_wfsize.py",
)
OFFLINE = (
    "backup/catalog.py", "backup/engine.py", "backup/vault.py", "backup/health.py",
    "nexus_adapter.py", "adapters/os_probes.py",
)
SIDECARS = {".admitted", ".dispatched", ".seen"}


def code_nodes(node):
    """Ignore comments and docstrings, not executable strings or nested code."""
    yield node
    for child in ast.iter_child_nodes(node):
        if isinstance(child, ast.Expr) and isinstance(child.value, ast.Constant) and isinstance(child.value.value, str):
            continue
        yield from code_nodes(child)


def atom(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return atom(node.value) + "." + node.attr
    return ""


def strings(node):
    return [part.value for part in code_nodes(node)
            if isinstance(part, ast.Constant) and isinstance(part.value, str)]


def production_files(root):
    folder = root / "scripts"
    if not folder.exists():
        return []
    return sorted(path for path in folder.rglob("*.py")
                  if not path.name.startswith("test_") and path.name != "conftest.py"
                  and not any(piece in {"fixtures", "__pycache__", ".venv"} for piece in path.parts))


def imports(node, module, name=None):
    if isinstance(node, ast.Import):
        if name is None:
            return any(alias.name == module or alias.name.startswith(module + ".") for alias in node.names)
        target = f"{module}.{name}"
        return any(alias.name == target or alias.name.startswith(target + ".") for alias in node.names)
    return (isinstance(node, ast.ImportFrom)
            and (node.module == module or (node.module or "").startswith(module + "."))
            and (name is None or any(alias.name in {name, "*"} for alias in node.names)))


def module_attr(node, aliases, name):
    return (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
            and node.value.id in aliases and node.attr == name)


def sidecar_writes(tree):
    """Follow simple local aliases so moving a suffix into a variable is not an escape."""
    tainted = set()

    def has_suffix(node):
        return bool(SIDECARS.intersection(strings(node))) or any(
            isinstance(part, ast.Name) and part.id in tainted for part in code_nodes(node))

    changed = True
    while changed:
        changed = False
        for node in code_nodes(tree):
            if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None and has_suffix(node.value):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                for target in targets:
                    if isinstance(target, ast.Name) and target.id not in tainted:
                        tainted.add(target.id)
                        changed = True
    found = []
    for node in code_nodes(tree):
        if not isinstance(node, ast.Call):
            continue
        call = atom(node.func)
        name = call.rsplit(".", 1)[-1]
        receiver = node.func.value if isinstance(node.func, ast.Attribute) else None
        args = list(node.args) + [item.value for item in node.keywords]
        if name in {"touch", "write_text", "write_bytes"} and receiver is not None and has_suffix(receiver):
            found.append(node)
        elif name == "open" and receiver is not None and has_suffix(receiver) and any(
                isinstance(value, ast.Constant) and isinstance(value.value, str)
                and any(flag in value.value for flag in ("w", "a", "x", "+")) for value in args):
            found.append(node)
        elif name in {"write_json", "write_json_atomic", "open"} and args and has_suffix(args[0]):
            if name != "open" or any(
                    isinstance(value, ast.Constant) and isinstance(value.value, str)
                    and any(flag in value.value for flag in ("w", "a", "x", "+")) for value in args[1:]):
                found.append(node)
        elif call == "os.open" and args and has_suffix(args[0]) and any(
                isinstance(part, ast.Attribute) and part.attr in {"O_CREAT", "O_WRONLY", "O_RDWR"}
                for part in code_nodes(node)):
            found.append(node)
    return found


def verified_success_suffix_nodes(tree):
    """A verify-only prefix branch still writes the preserved verify-success file."""
    permitted = set()
    for node in ast.walk(tree):
        bodies = []
        if isinstance(node, ast.If) and isinstance(node.test, ast.Compare):
            test = node.test
            if isinstance(test.left, ast.Name) and test.left.id == "prefix" and len(test.ops) == 1 \
                    and isinstance(test.ops[0], ast.In) and len(test.comparators) == 1:
                try:
                    values = set(ast.literal_eval(test.comparators[0]))
                except (TypeError, ValueError):
                    values = set()
                if values and values <= {"verify-", "verify-one-"}:
                    bodies = node.body
        elif isinstance(node, ast.For) and isinstance(node.target, ast.Name) and node.target.id == "prefix":
            try:
                values = set(ast.literal_eval(node.iter))
            except (TypeError, ValueError):
                values = set()
            if values and values <= {"verify-", "verify-one-"}:
                bodies = node.body
        for body in bodies:
            permitted.update(id(part) for part in ast.walk(body))
    return permitted


def witness_singleton_lock_nodes(tree):
    """capture_witness records Witness.singleton_lock_target without probing live holders."""
    permitted = set()
    for node in tree.body:
        if not (isinstance(node, ast.FunctionDef) and node.name == "capture_witness"):
            continue
        returns_witness = any(
            isinstance(part, ast.Call) and atom(part.func) == "Witness"
            and any(kw.arg == "singleton_lock_target" for kw in part.keywords)
            for part in code_nodes(node)
        )
        probes_holders = any(
            (isinstance(part, (ast.FunctionDef, ast.AsyncFunctionDef)) and part is not node)
            or (isinstance(part, ast.Call) and atom(part.func).split(".")[-1] in {
                "gethostname", "uname", "pid_is_alive", "proc_witness", "kill", "rsplit", "split",
                "rpartition", "partition", "match", "search", "fullmatch",
                "find_singleton_locks", "parse_singleton_lock", "scan_proc_fds", "lock_held",
            })
            or (isinstance(part, ast.Name) and part.id in {"HolderEvidence", "PROC", "proc_root"})
            for part in code_nodes(node)
        )
        if returns_witness and not probes_holders:
            permitted.update(id(part) for part in code_nodes(node))
    return permitted


def violations(root, number):
    """Return actionable file:line findings for one locked §5 negative predicate."""
    findings = []

    def hit(path, node, detail):
        findings.append(f"{path.relative_to(root)}:{getattr(node, 'lineno', 1)}: {detail}")

    for path in production_files(root):
        relative = path.relative_to(root / "scripts").as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
        nodes = list(code_nodes(tree))
        oc_common_aliases = {
            alias.asname or alias.name
            for node in nodes
            if isinstance(node, ast.Import)
            for alias in node.names
            if alias.name == "oc_common"
        }
        if number == 1 and relative != "nexus_adapter.py":
            for node in nodes:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in {
                        "_parse_nexus_snapshot_v1", "_nodes_snapshot"}:
                    hit(path, node, "retired private snapshot decoder")
                elif isinstance(node, ast.ImportFrom) and any(alias.name in {
                        "_parse_nexus_snapshot_v1", "_nodes_snapshot"} for alias in node.names):
                    hit(path, node, "retired private snapshot import")
                elif isinstance(node, ast.Call) and atom(node.func).split(".")[-1] in {
                        "_parse_nexus_snapshot_v1", "_nodes_snapshot"}:
                    hit(path, node, "retired private snapshot call")
                elif isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant) and node.slice.value == "nodes_export":
                    hit(path, node, "raw nodes_export decoder")
                elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get" \
                        and node.args and isinstance(node.args[0], ast.Constant) and node.args[0].value == "nodes_export":
                    hit(path, node, "raw nodes_export decoder")
        elif number == 2:
            if relative in {"backup/decisions.py", "backup/vault.py", "oc_census.py"}:
                witness_nodes = witness_singleton_lock_nodes(tree) if relative == "backup/decisions.py" else set()
                for node in nodes:
                    scanning_call = (isinstance(node, ast.Call) and atom(node.func).split(".")[-1] in {
                        "scandir", "iterdir", "glob", "rglob", "readlink", "read_text", "read_bytes", "open"})
                    if isinstance(node, (ast.For, ast.While, ast.comprehension)) or scanning_call:
                        text = " ".join(strings(node))
                        singleton_scan = "SingletonLock" in text and id(node) not in witness_nodes
                        proc_scan = "/proc/locks" in text or (
                            "/proc" in text and any(part in text for part in ("/fd", "statm")))
                        if singleton_scan or proc_scan:
                            hit(path, node, "private OS holder or process scan")
                    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in {
                            "_scan_proc_fds", "_parse_singleton_lock", "_find_singleton_locks",
                            "_holders", "_lock_held", "_processes"}:
                        hit(path, node, "retired private OS probe")
            if relative in {"backup/decisions.py", "adapters/os_probes.py"}:
                for node in nodes:
                    if isinstance(node, ast.Call) and atom(node.func) in {"os.kill", "kill"}:
                        if len(node.args) >= 2 and isinstance(node.args[1], ast.Constant) and node.args[1].value == 0:
                            hit(path, node, "private kill-zero liveness check")
                    if isinstance(node, ast.Call):
                        text = " ".join(strings(node))
                        named_proc = any(isinstance(part, ast.Name) and part.id in {"PROC", "proc_root"}
                                         for part in code_nodes(node))
                        if ("/proc" in text or named_proc) and ("/stat" in text or "stat" in strings(node)):
                            hit(path, node, "private process stat reader")
        elif number == 3 and relative in OFFLINE:
            for node in nodes:
                if imports(node, "engine") or imports(node, "oc_meta"):
                    hit(path, node, "offline boundary imports the control plane")
                elif isinstance(node, ast.ImportFrom) and any(alias.name in {"Room", "Mail"} for alias in node.names):
                    hit(path, node, "offline boundary imports Room or Mail")
                elif isinstance(node, ast.Call) and atom(node.func).split(".")[-1] in {"__import__", "import_module"} \
                        and any(value == "engine" or value.startswith("engine.") or value == "oc_meta"
                                for value in strings(node)):
                    hit(path, node, "dynamic offline control-plane import")
        elif number == 4 and relative in {"backup/health.py", "oc_census.py"}:
            verify_only = verified_success_suffix_nodes(tree)
            for node in nodes:
                if isinstance(node, ast.Constant) and node.value in {"last-success.json", "library-last-success.json"} \
                        and id(node) not in verify_only:
                    hit(path, node, "retired success shim remains reachable")
        elif number == 5 and relative == "oc_census.py":
            for node in nodes:
                if (imports(node, "claude_headless.client")
                        or imports(node, "oc_common", "load_config")
                        or module_attr(node, oc_common_aliases, "load_config")):
                    hit(path, node, "private census host or config import")
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "_backup_config":
                    if any(isinstance(part, ast.ExceptHandler) and "ImportError" in ast.unparse(part.type)
                           for part in ast.walk(node) if isinstance(part, ast.ExceptHandler) and part.type is not None):
                        hit(path, node, "backup catalog ImportError fallback")
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "_backup_success":
                    if any(isinstance(part, ast.Name) and part.id == "list_snapshots" for part in ast.walk(node)) \
                            or any(value.startswith("library-") and value.endswith(".json") for value in strings(node)):
                        hit(path, node, "legacy backup success fallback")
        elif number == 6 and relative in {"oc_wfsize.py", "oc_archive_schedule.py"}:
            for node in sidecar_writes(tree):
                hit(path, node, "delivery sidecar write")
            if relative == "oc_wfsize.py":
                for node in nodes:
                    if isinstance(node, ast.Call) and "--deliver-size" in strings(node):
                        hit(path, node, "size notice subprocess hop")
        elif number == 7 and relative not in {"oc_common.py", "oc_export.py"} and not relative.startswith("engine/meta/"):
            for node in nodes:
                if (imports(node, "oc_common", "quick_policy")
                        or (isinstance(node, ast.Attribute) and node.attr == "quick_policy")
                        or (isinstance(node, ast.Call) and atom(node.func).split(".")[-1] == "quick_policy")
                        or (isinstance(node, ast.Call) and atom(node.func).split(".")[-1] == "getattr"
                            and len(node.args) >= 2 and isinstance(node.args[1], ast.Constant)
                            and node.args[1].value == "quick_policy")):
                    hit(path, node, "retired quick_policy caller")
        elif number == 8 and relative in {"oc_freeze.py", "oc_archive_alerts.py"}:
            for node in nodes:
                if any(imports(node, module) for module in ("oc_claude", "oc_agy")):
                    hit(path, node, "private runtime import")
                if isinstance(node, ast.Call) and (atom(node.func).split(".")[-1] in {
                        "oc_running_shells", "claude_in_flight", "agy_in_flight", "oc_sessions"}
                        or atom(node.func).startswith(("oc_claude.", "oc_agy."))):
                    hit(path, node, "private runtime call")
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "host_unreachable":
                    if any("host does not answer" in value or "KEPT NOW (" in value for value in strings(node)):
                        hit(path, node, "English hold classification")
        elif number == 9:
            for node in nodes:
                if relative == "oc_archive_schedule.py" and (
                        imports(node, "oc_common", "load_config")
                        or module_attr(node, oc_common_aliases, "load_config")):
                    hit(path, node, "local duty reads retired config")
                if relative == "oc_archive_sealed.py" and isinstance(node, ast.ImportFrom) \
                        and any(alias.name == "SessionPins" for alias in node.names):
                    hit(path, node, "sealed archive reads SessionPins")
                if relative in ARCHIVING:
                    if isinstance(node, ast.Constant) and isinstance(node.value, str) \
                            and ("#prog-root" in node.value or node.value == "prog-root"):
                        hit(path, node, "hardcoded program root tag")
                    if isinstance(node, (ast.Assign, ast.AnnAssign)):
                        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                        if any(isinstance(target, ast.Name) and target.id == "DOCK_TAGS" for target in targets) \
                                and isinstance(node.value, (ast.Tuple, ast.List, ast.Set)):
                            hit(path, node, "hardcoded Dock vocabulary")
        elif number == 10 and relative == "engine/room.py":
            for owner in (node for node in nodes if isinstance(node, ast.ClassDef) and node.name == "Room"):
                for method in (node for node in owner.body
                               if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "health"):
                    for node in code_nodes(method):
                        if isinstance(node, ast.Call):
                            call = atom(node.func)
                            if (call.split(".")[-1] in {"_host_lifecycle", "lifecycle_health", "begin_health",
                                                       "connect", "request", "_port"}
                                    or call.startswith(("oc_claude.", "oc_agy.", "Client("))):
                                hit(path, node, "Room.health performs a host RPC")
    if number == 4:
        for name in ("config/backup.json", "transcription-pane/static/help-content.js"):
            path = root / name
            if path.exists():
                for line, text in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                    if "scripts/.oc_config.json" in text:
                        findings.append(f"{name}:{line}: retired backup config declaration")
    return sorted(set(findings))


PLANTS = [
    (1, "scripts/oc_archive.py", 'def decode(value):\n    return value["nodes_export"]["nodes"]\n'),
    (2, "scripts/backup/decisions.py", 'import os\n\ndef scan(pid):\n    return os.kill(pid, 0)\n'),
    (3, "scripts/backup/engine.py", 'from engine.room import Room\n'),
    (4, "scripts/backup/health.py", 'def old(path):\n    return (path / "last-success.json").read_text()\n'),
    (5, "scripts/oc_census.py", 'from claude_headless.client import Client\n'),
    (6, "scripts/oc_archive_schedule.py",
     'def send(path):\n    sidecar = path.with_suffix(".admitted")\n    sidecar.write_text("sent")\n'),
    (7, "scripts/oc_archive_daily.py", 'from oc_common import quick_policy\n'),
    (8, "scripts/oc_freeze.py", 'def live():\n    import oc_agy\n    return oc_agy.state(None, "sid")\n'),
    (9, "scripts/oc_archive_sealed.py", 'from oc_pins import SessionPins\n'),
    (10, "scripts/engine/room.py",
     'class Room:\n    def health(self):\n        return self.door.lifecycle_health()\n'),
]


@pytest.mark.parametrize("number, relative, source", PLANTS, ids=[f"negative {n}" for n in range(1, 11)])
def test_c23_planted_violation_is_detected(tmp_path, number, relative, source):
    path = tmp_path / relative
    path.parent.mkdir(parents=True)
    path.write_text(source)
    found = violations(tmp_path, number)
    assert found and any(relative in row for row in found), f"guard {number} missed its planted violation"
    if number == 2:
        for extra in (
            'import os\n\ndef scan_locks(root):\n'
            '    return [os.readlink(e.path) for e in os.scandir(root) if e.name == "SingletonLock"]\n',
            'import os, socket\n\ndef capture_witness(path):\n'
            '    for e in os.scandir(path):\n'
            '        if e.name == "SingletonLock":\n'
            '            host, pid = os.readlink(e.path).rsplit("-", 1)\n'
            '            assert host == socket.gethostname()\n'
            '    return Witness(singleton_lock_target=None)\n',
            'import os\n\ndef capture_witness(path):\n'
            '    for entry in os.scandir("/proc/1/fd"):\n'
            '        pass\n'
            '    return Witness(singleton_lock_target=None)\n',
        ):
            path.write_text(extra)
            assert violations(tmp_path, 2), f"guard 2 missed secondary planted violation:\n{extra}"
    elif number == 5:
        path.write_text("import oc_common\noc_common.load_config()\n")
        assert violations(tmp_path, 5), "guard 5 missed oc_common.load_config attribute access"
    elif number == 7:
        for extra in (
            "import oc_common\nfn = oc_common.quick_policy\n",
            'import oc_common as common\ncommon.quick_policy("note")\n',
            'import oc_common\ngetattr(oc_common, "quick_policy")\n',
        ):
            path.write_text(extra)
            assert violations(tmp_path, 7), f"guard 7 missed secondary planted violation:\n{extra}"
    path.write_text("def clean():\n    return None\n")
    assert violations(tmp_path, number) == [], "the same guard must accept removal of its violation"


@pytest.mark.parametrize("number", range(1, 11), ids=[f"negative {n}" for n in range(1, 11)])
def test_c23_live_repository_has_no_locked_negative_postcondition(number):
    assert violations(ROOT, number) == [], f"W7 negative postcondition {number}:\n" + "\n".join(violations(ROOT, number))


@pytest.mark.parametrize("relative, source", [
    ("scripts/oc_archive_inventory.py", 'DOCK_TAGS = ("#wfy-ns", "#mealplan-docks")\n'),
    ("scripts/oc_archive_cut.py", 'ROOT = "#prog-root"\n'),
    ("scripts/oc_archive_schedule.py", 'from oc_common import load_config\n'),
    ("scripts/oc_archive_alerts.py", 'def host_unreachable(row):\n    return "host does not answer" in row["why"]\n'),
    ("scripts/oc_wfsize.py", 'import subprocess\nsubprocess.run(["oc.sh", "archive_schedule", "--deliver-size"])\n'),
    ("scripts/adapters/os_probes.py", 'from pathlib import Path\nPath(f"/proc/{42}/stat").read_text()\n'),
])
def test_c23_secondary_paths_and_indirect_writes_are_not_loopholes(tmp_path, relative, source):
    number = (9 if relative.endswith(("oc_archive_inventory.py", "oc_archive_cut.py", "oc_archive_schedule.py"))
              else 8 if relative.endswith("oc_archive_alerts.py")
              else 6 if relative.endswith("oc_wfsize.py") else 2)
    path = tmp_path / relative
    path.parent.mkdir(parents=True)
    path.write_text(source)
    assert violations(tmp_path, number)
    if relative.endswith("oc_archive_schedule.py"):
        path.write_text("import oc_common as common\ncommon.load_config()\n")
        assert violations(tmp_path, 9)


def test_c23_legacy_sidecar_reads_unlinks_and_verify_success_are_permitted(tmp_path):
    path = tmp_path / "scripts/oc_archive_schedule.py"
    path.parent.mkdir()
    path.write_text('def migrate(path):\n'
                    '    if path.with_suffix(".admitted").exists():\n'
                    '        path.with_suffix(".admitted").unlink()\n')
    health = path.parent / "backup/health.py"
    health.parent.mkdir()
    health.write_text('def verify(path):\n    return (path / "verify-last-success.json").read_text()\n')
    decisions = path.parent / "backup/decisions.py"
    decisions.write_text(
        'import os\n\n'
        'def capture_witness(path):\n'
        '    locks = []\n'
        '    for entry in os.scandir(path):\n'
        '        if entry.name == "SingletonLock":\n'
        '            locks.append(os.readlink(entry.path))\n'
        '    return Witness(singleton_lock_target=locks[0] if locks else None)\n'
    )
    desk = path.parent / "oc_desk.py"
    desk.write_text('import oc_common\nimport oc_common as common\ncommon.cap_line("x", 10)\n')
    assert violations(tmp_path, 6) == violations(tmp_path, 4) == violations(tmp_path, 2) == violations(tmp_path, 7) == []


def test_w7_existing_engine_guard_allowlists_are_narrowed_not_emptied():
    tree = ast.parse((ROOT / "scripts/test_engine_guards.py").read_text())
    assignment = next(node for node in ast.walk(tree) if isinstance(node, ast.Assign)
                      and any(isinstance(target, ast.Name) and target.id == "W1F3_W7_QUICK_POLICY"
                              for target in node.targets))
    assert isinstance(assignment.value, ast.Call) and atom(assignment.value.func) == "frozenset"
    assert set(ast.literal_eval(assignment.value.args[0])) == {"oc_export.py"}
    # The exported reader remains outside this unit; only the two backup exceptions leave.
    known = next(node for node in ast.walk(tree) if isinstance(node, ast.Assign)
                 and any(isinstance(target, ast.Name) and target.id == "W2C_BASE_PIN_KNOWN_RED"
                         for target in node.targets))
    assert isinstance(known.value, ast.Dict)
    private = next(value for key, value in zip(known.value.keys, known.value.values)
                   if isinstance(key, ast.Constant) and key.value == "private_witnesses")
    assert not any("scripts/backup/decisions.py" in value for value in strings(private))
