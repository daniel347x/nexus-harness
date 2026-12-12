"""Immutable C23 guards for every Part B §B4 negative postcondition.

The scanners accept fixture source maps: each prohibition has a clean control
and a planted counterexample. A mere comment or a proc_witness name elsewhere
does not discharge a live forbidden path. Scope is checked per non-merge commit
that touches W6-Ops-IPC production files, not by freezing a peer unit's files
across the program's parallel integration history.
"""
from __future__ import annotations

import ast
from functools import lru_cache
from pathlib import Path
import re
import subprocess

import pytest

from test_w6_ops_ipc_p1_prelude import ROOT, SCRIPT_WRAPPERS


BASE = "fa0fcedf717fa08b0027567ab4cc3edc8453a757"
UNIT_TIP = "eab946698977f5569713cbc55876c6429e67ee99"
SHARED = {"scripts/_published_source_prelude.sh", "scripts/source_entry.sh"}
PROXY = "proxy/oc_payload_proxy.sh"
PANE = "transcription-pane/start.sh"
WAKE = "scripts/stallwatch/wake.sh"
LOAD = "scripts/stallwatch/load_recorder.sh"
VITALS = "scripts/oc_vitals.py"
UNIT_PRODUCTION = {
    *(f"scripts/{name}" for name in SCRIPT_WRAPPERS),
    "scripts/_published_source_prelude.sh", "scripts/source_entry.sh",
    "scripts/published_source.py", "scripts/_oc_wsl_env.sh", VITALS, "plugins/source-context.ts",
    "scripts/proc_witness.py", PROXY, PANE, WAKE, LOAD,
    "scripts/oc_engine.py", "scripts/oc_managers.py", "scripts/oc_receipt.py",
    "scripts/oc_archive_schedule.py", "scripts/oc_optimizer.py",
    "scripts/oc_restart.py", "scripts/oc_upgrade_watch.py",
}
UNIT_FILES = UNIT_PRODUCTION | {
    "docs/architecture/opc-runtime-code.md", "docs/architecture/opc-engine-check.md",
    *(f"scripts/test_w6_ops_ipc_{part}.py" for part in (
        "p1_prelude", "p2_witness_stallwatch", "p3_health", "p4_receipts", "guards")),
}


def shell_code(text: str) -> str:
    """Discard full-line comments, retaining live heredoc code and shell continuations."""
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#")).replace("\\\n", " ")


def refs(text: str) -> set[str]:
    return set(re.findall(r"\$(?:\{)?([A-Za-z_][A-Za-z_0-9]*)", text))


def inline_prelude_violations(files: dict[str, str]) -> list[str]:
    bad = []
    for path, raw in files.items():
        if not path.endswith(".sh") or path in SHARED:
            continue
        code = shell_code(raw)
        if ".published-source.json" not in code:
            continue
        # Both an existence-based source handoff and a wrapper-owned JSON parser
        # recreate the superseded prelude. A shared --read-mode call alone does not.
        parser = re.search(r"\bjson\.(?:load|loads)\s*\(|\bjq\b", code)
        handoff = "source_entry.sh" in code and bool(re.search(r"\[\[?\s+!?\s*-f\b", code))
        if parser or handoff:
            bad.append(path)
    return bad


def proxy_pid_violations(text: str) -> list[str]:
    code = shell_code(text)
    bad = []
    stat_vars = set()
    for line in code.splitlines():
        if "/proc/" in line and re.search(r"\b[A-Za-z_]\w*=", line):
            stat_vars.update(re.findall(r"\b([A-Za-z_]\w*)=", line))
        if re.search(r"\bawk\b[^\n]*\$3\b", line) and (
            "/proc/" in line or refs(line) & stat_vars
        ):
            bad.append("proxy awk state field")
    process_ss = re.search(r"\bss\s+(?:-[A-Za-z]*p[A-Za-z]*\b|[^\n]*\s-[A-Za-z]*p[A-Za-z]*\b)", code)
    pid_grep = re.search(r"\bgrep\b[^\n]*(?:pid=|pid\\?=)", code)
    if process_ss and pid_grep:
        bad.append("proxy ss PID text")
    return bad


def load_pid_violations(text: str) -> list[str]:
    code = shell_code(text)
    bad = []
    if re.search(r"\bpgrep\s+[^\n]*-[A-Za-z]*f[A-Za-z]*(?:\s|$)", code):
        bad.append("load pgrep command-line match")
    stat_vars = set()
    for line in code.splitlines():
        if re.search(r"/proc/[^\n]*/task/[^\n]*/stat", line):
            stat_vars.update(re.findall(r"\b([A-Za-z_]\w*)=", line))
            if re.search(r"\bawk\b", line):
                bad.append("load raw task stat awk")
        elif re.search(r"\bawk\b", line) and refs(line) & stat_vars:
            bad.append("load raw task stat awk")
    return bad


def wake_text_violations(text: str) -> list[str]:
    """Follow CLI output variables and peek output files to grep/awk sinks."""
    code = shell_code(text)
    lines = code.splitlines()
    cli_read = re.compile(r"\bview\s+--running\b|\bpeek\b")
    assignments = re.compile(r"\b([A-Za-z_]\w*)=(.*)")
    tainted, files = set(), set()
    for line in lines:
        if cli_read.search(line):
            found = assignments.search(line)
            if found:
                tainted.add(found[1])
            for target in re.findall(r">\s*([^\s;]+)", line):
                if target != "&1":
                    files.add(target.strip("\"'"))
    changed = True
    while changed:
        changed = False
        for line in lines:
            found = assignments.search(line)
            if found and (refs(found[2]) & tainted or
                          any(path and path in found[2].replace('"', "").replace("'", "") for path in files)):
                if found[1] not in tainted:
                    tainted.add(found[1])
                    changed = True
    bad = []
    for number, line in enumerate(lines, 1):
        sink = re.search(r"(?:^|[;|(&])\s*(?:command\s+)?(?:grep|awk)\b", line)
        if sink and (cli_read.search(line) or refs(line) & tainted or
                     any(path and path in line.replace('"', "").replace("'", "") for path in files)):
            bad.append(f"wake CLI text sink at line {number}")
    return bad


def pane_pid_violations(text: str) -> list[str]:
    code = shell_code(text)
    lines = code.splitlines()
    bad = []
    for number, line in enumerate(lines):
        if not re.search(r"\bkill\s+-0\b", line):
            continue
        # Inspect the actual liveness expression or its local control block, not
        # a module-wide mention that an unrelated function happens to contain.
        start = max(0, number - 5)
        end = min(len(lines), number + 2)
        local = "\n".join(lines[start:end])
        checked = re.search(r"proc_witness(?:\.py)?[^\n]*\bverify\b|witness_matches\s*\(", local)
        if not checked:
            bad.append(f"pane bare PID liveness at line {number + 1}")
    return bad


def dotted(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return f"{dotted(node.value)}.{node.attr}"
    return ""


def vitals_identity_violations(text: str) -> list[str]:
    tree = ast.parse(text)
    aliases = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            aliases.update({alias.asname or alias.name: alias.name for alias in node.names})
        elif isinstance(node, ast.ImportFrom):
            aliases.update({alias.asname or alias.name: f"{node.module}.{alias.name}" for alias in node.names})
    functions = {node.name: node for node in tree.body
                 if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
    pending, seen, bad = ["published_commit"], set(), []
    while pending:
        name = pending.pop()
        if name in seen or name not in functions:
            continue
        seen.add(name)
        for call in (node for node in ast.walk(functions[name]) if isinstance(node, ast.Call)):
            raw = dotted(call.func)
            first, dot, tail = raw.partition(".")
            resolved = aliases.get(first, first) + (dot + tail if dot else "")
            if resolved in ("json.loads", "json.load"):
                bad.append(f"vitals raw manifest JSON in {name}")
            if isinstance(call.func, ast.Name) and call.func.id in functions:
                pending.append(call.func.id)
    return bad


def unit_scope_violations(changed_paths) -> list[str]:
    """Use an individual implementation delta, never the cumulative peer-unit diff."""
    return sorted(set(changed_paths) - UNIT_FILES)


def assignment(text: str, name: str) -> str:
    tree = ast.parse(text)
    for node in tree.body:
        targets = node.targets if isinstance(node, ast.Assign) else [node.target] if isinstance(node, ast.AnnAssign) else []
        if any(isinstance(target, ast.Name) and target.id == name for target in targets):
            return ast.dump(node, include_attributes=False)
    raise AssertionError(f"the locked assignment {name} is missing")


def git(*args: str) -> str:
    done = subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
    return done.stdout


@lru_cache(maxsize=None)
def baseline(path: str) -> str:
    return git("show", f"{BASE}:{path}")


def production_shells() -> dict[str, str]:
    files = {}
    for folder in ("scripts", "proxy", "transcription-pane"):
        for path in (ROOT / folder).rglob("*.sh"):
            relative = path.relative_to(ROOT)
            if "tests" not in relative.parts and not path.name.startswith("test_"):
                files[relative.as_posix()] = path.read_text(encoding="utf-8")
    return files


@pytest.mark.parametrize("postcondition", [
    "one manifest prelude", "proxy PID probes", "load PID probes",
    "wake structured reads", "pane identity checks", "vitals shared identity",
])
def test_b4_negative_postconditions_on_real_production_source(postcondition):
    if postcondition == "one manifest prelude":
        bad = inline_prelude_violations(production_shells())
    elif postcondition == "proxy PID probes":
        bad = proxy_pid_violations((ROOT / PROXY).read_text())
    elif postcondition == "load PID probes":
        bad = load_pid_violations((ROOT / LOAD).read_text())
    elif postcondition == "wake structured reads":
        bad = wake_text_violations((ROOT / WAKE).read_text())
    elif postcondition == "pane identity checks":
        bad = pane_pid_violations((ROOT / PANE).read_text())
    else:
        bad = vitals_identity_violations((ROOT / VITALS).read_text())
    assert not bad, f"{postcondition}: {bad}"


@pytest.mark.parametrize("path,name", [
    ("scripts/oc_engine.py", "UNITS"), ("scripts/oc_engine.py", "MAIL_UNITS"),
    ("scripts/oc_tripwire.py", "DEFAULT_TIMERS"),
])
def test_b4_w2c_assignments_have_zero_edits(path, name):
    assert assignment((ROOT / path).read_text(), name) == assignment(baseline(path), name)


def test_b4_implementation_commits_do_not_edit_peer_units():
    # The immutable certified unit owns this scope proof. Later joins and independently authorized main fixes
    # are not Ops implementation commits; all live negative postconditions above still scan the joined tree.
    commits = git("rev-list", "--no-merges", f"{BASE}..{UNIT_TIP}", "--", *sorted(UNIT_PRODUCTION)).splitlines()
    bad = {}
    for commit in commits:
        paths = git("diff-tree", "--no-commit-id", "--name-only", "-r", commit).splitlines()
        if found := unit_scope_violations(paths):
            bad[commit] = found
    assert not bad, f"W6-Ops-IPC implementation commits edited files outside Part B: {bad}"


@pytest.mark.parametrize("path,snippet", [
    ("scripts/copied_wrapper.sh",
     'if [ ! -f "$HERE/../.published-source.json" ]; then\n'
     'exec bash "$HERE/source_entry.sh" scripts/copied_wrapper.sh -- "$@"\nfi\n'),
    ("proxy/copied_wrapper.sh",
     'manifest="$HERE/../.published-source.json"\n'
     'python3 -c \'import json; json.load(open("manifest"))\'\n'),
    ("transcription-pane/copied_wrapper.sh",
     'jq .mode "$HERE/../.published-source.json"\n'),
])
def test_planted_inline_preludes_are_rejected_outside_the_two_owners(path, snippet):
    assert inline_prelude_violations({path: "# fixture wrapper\n" + snippet}) == [path]
    for allowed in SHARED:
        assert inline_prelude_violations({allowed: snippet}) == []


@pytest.mark.parametrize("snippet", [
    'alive() { test "$(awk \'{print $3}\' "/proc/$1/stat")" != Z; }\n',
    'state="$(awk \'{ print $3 }\' /proc/${pid}/stat)"\n',
    'listeners() { ss -ltnp "sport = :$PORT"; }\nlisteners | grep -oE "pid=[0-9]+"\n',
    'ss -Hltnpe "sport = :$PORT" | grep -E "pid=$pid,"\n',
])
def test_planted_proxy_pid_scrapers_are_rejected(snippet):
    assert proxy_pid_violations(snippet)


@pytest.mark.parametrize("snippet", [
    "pid=$(pgrep -f 'opencode serve --service')\n",
    'pid=$(pgrep -af "opencode serve")\n',
    'cpu=$(awk \'{print $14+$15}\' "/proc/$pid/task/$pid/stat")\n',
    'stat="/proc/$pid/task/$pid/stat"\ncpu=$(awk \'{print $14+$15}\' "$stat")\n',
])
def test_planted_load_recorder_pid_scrapers_are_rejected(snippet):
    assert load_pid_violations(snippet)


@pytest.mark.parametrize("snippet", [
    'bash "$OC" view --running | grep "^RUNNING"\n',
    'V=$(bash "$OC" view --running)\nprintf "%s" "$V" | awk \'{print $2}\'\n',
    'bash "$OC" peek --sid "$s" --json > "/private/$s.txt"\n'
    'F=/private/$s.txt\nTITLE=$(grep "^▶" "$F")\n',
    'V=$(bash "$OC" view --running)\nM="$V"\nT=$(echo "$M" | awk \'{print $2}\')\n',
])
def test_planted_wake_cli_text_scraping_is_rejected(snippet):
    assert wake_text_violations(snippet)


@pytest.mark.parametrize("snippet", [
    'running() { [ -f "$PID" ] && kill -0 "$(cat "$PID")" 2>/dev/null; }\n',
    '# proc_witness.py verify exists elsewhere\nrunning() { kill -0 "$pid"; }\n',
    'elsewhere() { python3 proc_witness.py verify --file "$REG"; }\n'
    + "\n" * 8 + 'running() { kill -0 "$pid"; }\n',
])
def test_planted_bare_pane_pid_checks_are_rejected_even_with_an_unrelated_marker(snippet):
    assert pane_pid_violations(snippet)


@pytest.mark.parametrize("snippet", [
    "import json\n"
    "def published_commit():\n    return json.loads(manifest.read_text()).get('commit')\n",
    "from json import loads as decode\n"
    "def published_commit():\n    return decode(manifest.read_text()).get('commit')\n",
    "import json as j\n"
    "def private_reader():\n    return j.loads(manifest.read_text()).get('commit')\n"
    "def published_commit():\n    return private_reader()\n",
])
def test_planted_vitals_raw_json_bypasses_are_rejected_including_aliases_and_helpers(snippet):
    assert vitals_identity_violations(snippet)


@pytest.mark.parametrize("path", [
    "scripts/oc_tripwire.py", "scripts/engine/alloc/store.py", "scripts/engine/room.py",
    "scripts/oc_allocator_loop.py", "scripts/allocator_actuation.py", "scripts/oc_posture.py",
    "scripts/oc_quick.py", "scripts/oc_launch.py", "scripts/oc_export_layout.py",
    "scripts/engine/capture.py", "scripts/runon_detector.py", "scripts/test_engine_guards.py",
])
def test_planted_peer_file_edits_are_rejected_by_the_unit_delta_guard(path):
    assert unit_scope_violations({"scripts/oc_engine.py", path}) == [path]
    assert unit_scope_violations(UNIT_FILES) == []


@pytest.mark.parametrize("path,name", [
    ("scripts/oc_engine.py", "UNITS"), ("scripts/oc_tripwire.py", "DEFAULT_TIMERS"),
])
def test_planted_w2c_assignment_changes_are_detected(path, name):
    before = baseline(path)
    tree = ast.parse(before)
    for node in tree.body:
        targets = node.targets if isinstance(node, ast.Assign) else []
        if any(isinstance(target, ast.Name) and target.id == name for target in targets):
            node.value = ast.Constant(value="planted violation")
            break
    after = ast.unparse(ast.fix_missing_locations(tree))
    assert assignment(before, name) != assignment(after, name)


def test_guard_clean_controls_allow_the_required_shared_and_structured_paths():
    assert inline_prelude_violations({
        "scripts/oc.sh": 'OPC_PRELUDE_SCRIPT=scripts/oc.sh\nsource "$HERE/_published_source_prelude.sh"\n',
        "scripts/source_entry.sh": 'python3 -c \'import json\' ".published-source.json"\n',
    }) == []
    assert proxy_pid_violations('ss -Hltnpe "sport = :$PORT" | grep -oE "ino:[0-9]+"\n') == []
    assert load_pid_violations('rss=$(awk \'/VmRSS/{print $2}\' "/proc/$pid/status")\n') == []
    assert wake_text_violations(
        'V=$(bash "$OC" view --running --json)\nprintf "%s" "$V" | python3 parse_json.py\n'
        'grep "local diagnostic" /fixture/local.log\n') == []
    assert pane_pid_violations('running() { python3 proc_witness.py verify --file "$REG"; }\n') == []
    assert vitals_identity_violations(
        "from published_source import identity_from_file\n"
        "def published_commit():\n    return (identity_from_file(__file__) or {}).get('commit')\n"
        "import json\n"
        "def unrelated_telemetry():\n    return json.loads('{}')\n") == []
