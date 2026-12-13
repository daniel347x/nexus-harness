"""W5-B.8 deletion fences and planted violations, independent of the Train 4A engine guard owner."""
import ast
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent
FILES = ("engine/store.py", "engine/meta/closes.py", "session_card.py", "oc_receipt.py", "oc_preflight.py",
         "oc_allocator_demand.py", "oc_allocator_plan.py", "allocator_stability/oracle.py",
         "oc_allocator_loop.py", "oc_allocator_price.py", "oc.sh", "oc_seat.sh", "restart_oc_server.sh",
         "prompt_composer.py", "agent_catalog.py", "run_tests.sh")
CALLERS = ("oc_running.py", "oc_running_accounts.py", "oc_peek.py", "engine/switchboard/admission.py",
           "stallwatch/wake.sh")


def packed_lookup(text):
    """A lookup may use a typed key, never an inline pipe-packed string or f-string."""
    for node in ast.walk(ast.parse(text)):
        key = (node.args[0] if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
               and node.func.attr == "get" and node.args else node.slice if isinstance(node, ast.Subscript) else None)
        if isinstance(key, ast.JoinedStr) and any(isinstance(part, ast.Constant) and isinstance(part.value, str)
                                                  and "|" in part.value for part in key.values):
            return True
        if isinstance(key, ast.Constant) and isinstance(key.value, str) and "|" in key.value:
            return True
    return False


def named_nodes(text):
    """Imported and referenced symbols, including aliases; comments and display prose do not count."""
    names = set()
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, ast.Attribute):
            names.add(node.attr)
        elif isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            names.add(node.module or "")
            names.update(alias.name for alias in node.names)
    return names


def caller_violations(sources):
    errors = []
    banned = {"oc_get", "oc_list", "oc_sessions", "oc_status", "claude_inventory", "db_sessions", "agy_inventory",
              "oc_running_shells", "host_record", "usage_facts", "sqlite3", "usage_db_store", "room_inventory"}
    for path in ("oc_running.py", "oc_running_accounts.py"):
        if named_nodes(sources[path]) & banned:
            errors.append(f"non-Room running reader in {path}")
    collect = body(sources["oc_running.py"], "collect_running")
    if not all(token in collect for token in ("Room.open()", "room.sessions(running=True", "cursor=cursor",
                                               'page.get("has_more")', 'page.get("next_cursor")',
                                               "room.store.close()")):
        errors.append("running pagination or store cleanup missing")
    admission = body(sources["engine/switchboard/admission.py"], "_running")
    if ("from oc_running import running_envelope" not in admission
            or named_nodes(admission) & (banned | {"collect_running", "build_running_json"})):
        errors.append("admission bypasses shared running envelope")
    peek = sources["oc_peek.py"]
    helpers = ("_room_targets", "_resolve_in_room", "_room_prefix_rows", "_sid_lookup", "_room_target", "_open_room")
    if any(named_nodes(body(peek, name)) & (banned | {"connect", "resolve_id", "archived_sessions"})
           for name in helpers):
        errors.append("peek SID resolver reads around Room")
    run = ast.parse(body(peek, "run")).body[0]
    branch = next(node for node in run.body if isinstance(node, ast.If)
                  and isinstance(node.test, ast.Attribute) and node.test.attr == "sid")
    prefix = run.body[:run.body.index(branch)]
    sid_only = ast.unparse(ast.Module(body=[*prefix, *branch.body], type_ignores=[]))
    if "_room_targets" not in named_nodes(sid_only) or named_nodes(sid_only) & banned:
        errors.append("peek SID path enters a native inventory")
    wake = "\n".join(line for line in sources["stallwatch/wake.sh"].splitlines()
                     if not line.lstrip().startswith("#"))
    if any(token in wake for token in ('view --running', ' peek ', 'anthropic/|deepseek|openrouter', 'if not sids:')):
        errors.append("stall watcher uses a retired reader or fallback")
    if not all(token in wake for token in ('"room", "sessions"', "--running", "--provider", '"room", "turns"',
                                           "has_more", "next_cursor", "tool_states")):
        errors.append("stall watcher Room pagination or tool-state contract missing")
    return errors


def body(source, name):
    tree = ast.parse(source)
    node = next(n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name)
    return ast.get_source_segment(source, node)


def violations(sources):
    errors = []
    opener = body(sources["engine/store.py"], "open")
    if not all(word in opener for word in ("_canonical_live_path()", "_is_unadmitted_git_checkout()",
                                          "OC_TEST_ISOLATION", "PYTEST_CURRENT_TEST", '"pytest" in sys.modules')):
        errors.append("live store isolation missing")
    def recursive_copy(text):
        return any(isinstance(node, ast.Call) and (
            isinstance(node.func, ast.Attribute) and node.func.attr == "deepcopy"
            or isinstance(node.func, ast.Name) and node.func.id == "deepcopy")
                   for node in ast.walk(ast.parse(text)))
    if recursive_copy(body(sources["session_card.py"], "_from_stored")):
        errors.append("stored card recursive copying")
    close = sources["engine/meta/closes.py"]
    if recursive_copy(body(close, "project_assessment")):
        errors.append("close projection recursive copying")
    health = ast.parse(body(close, "health_summary"))
    for node in ast.walk(health):
        if (isinstance(node, ast.Constant) and isinstance(node.value, str)
                and "last_error" in node.value and "witness_missing" in node.value):
            errors.append("session witness poisons host durability")
    if 'in ("host_unreachable", "witness_missing")' in body(close, "step"):
        errors.append("session witness poisons runtime dispatch")
    for path in ("oc_allocator_demand.py", "oc_allocator_plan.py", "allocator_stability/oracle.py",
                 "oc_allocator_loop.py", "oc_allocator_price.py"):
        text = sources[path]
        if packed_lookup(text) or any(token in text for token in (
                'rpartition("|")', 'partition("|")', "_price_entry(", "_price_parts(",
                "_split_pair(", "_seat_account(", "_typed_prices(", "_price_cells(")):
            errors.append(f"packed allocator shim in {path}")
    if "VARIANTS =" in sources["oc_preflight.py"]:
        errors.append("local effort registry")
    if "model_catalog.canonical_efforts()" not in body(sources["oc_preflight.py"], "thinking_level_check"):
        errors.append("preflight bypasses the model effort registry")
    render = body(sources["agent_catalog.py"], "render_opencode_agent_md")
    profiles = body(sources["prompt_composer.py"], "check_all_profiles")
    if "prompt_composer.LEAK_RE.search(body)" not in render or "LEAK_RE.search(" not in profiles:
        errors.append("prompt marker checks do not share one owner")
    receipt = body(sources["oc_receipt.py"], "_env_receipt_file")
    if not all(token in receipt for token in ("OC_RECEIPT_PID", "str(os.getpid())", "return None")):
        errors.append("receipt process ownership missing")
    for path in ("oc.sh", "oc_seat.sh", "restart_oc_server.sh"):
        if 'OC_RECEIPT_PID="$$"' not in sources[path] or "unset OC_RECEIPT_FILE OC_RECEIPT_PID" not in sources[path]:
            errors.append(f"launcher receipt custody missing in {path}")
    if 'export OC_RECEIPT_PID="$BASHPID"' not in sources["oc.sh"]:
        errors.append("non-exec launcher receipt owner missing")
    if not all(token in sources["run_tests.sh"] for token in (
            "export OC_TEST_ISOLATION=1", 'export OC_ENGINE_DIR="$run/engine-isolated"')):
        errors.append("test runner private store isolation missing")
    return errors


def test_landed_core_has_no_retired_paths():
    assert violations({path: (SCRIPTS / path).read_text() for path in FILES}) == []


def test_running_callers_have_no_retired_paths():
    assert caller_violations({path: (SCRIPTS / path).read_text() for path in CALLERS}) == []


@pytest.mark.parametrize(("path", "old", "new", "expected"), [
    ("oc_running.py", "from oc_client import model_ref_str",
     "from oc_client import model_ref_str, oc_list as other_reader",
     "non-Room running reader in oc_running.py"),
    ("oc_running_accounts.py", "from __future__ import annotations",
     "from __future__ import annotations\nfrom oc_claude_view import host_record as hidden_reader",
     "non-Room running reader in oc_running_accounts.py"),
    ("oc_running_accounts.py", "from __future__ import annotations",
     "from __future__ import annotations\nimport sqlite3 as hidden_reader",
     "non-Room running reader in oc_running_accounts.py"),
    ("oc_running.py", 'page.get("has_more")', 'page.get("truncated")',
     "running pagination or store cleanup missing"),
    ("engine/switchboard/admission.py", "from oc_running import running_envelope",
     "from oc_running import collect_running", "admission bypasses shared running envelope"),
    ("oc_peek.py", "return Room.open()", "return oc_sessions()", "peek SID resolver reads around Room"),
    ("oc_peek.py", "targets, status, room_ok = await asyncio.to_thread(_room_targets, args.sid)",
     "targets, status, room_ok = oc_sessions(), {}, {}", "peek SID path enters a native inventory"),
    ("stallwatch/wake.sh", '"room", "sessions"', '"view --running"', "stall watcher uses a retired reader or fallback"),
    ("stallwatch/wake.sh", '"room", "turns"', '"peek --sid"', "stall watcher Room pagination or tool-state contract missing"),
])
def test_running_guards_reject_planted_side_paths(path, old, new, expected):
    sources = {p: (SCRIPTS / p).read_text() for p in CALLERS}
    assert old in sources[path]
    sources[path] = sources[path].replace(old, new)
    assert expected in caller_violations(sources)


@pytest.mark.parametrize("path", ["oc_allocator_demand.py", "oc_allocator_plan.py", "allocator_stability/oracle.py",
                                 "oc_allocator_loop.py", "oc_allocator_price.py"])
def test_all_five_allocator_guards_reject_the_actual_packed_get(path):
    sources = {p: (SCRIPTS / p).read_text() for p in FILES}
    # The fifth price site was an f-string .get fallback, not a partition call.
    sources[path] += '\ndef planted_multiplier(multipliers, key):\n    return multipliers.get(f"{key[0]}|{key[1]}")\n'
    assert f"packed allocator shim in {path}" in violations(sources)


@pytest.mark.parametrize(("path", "old", "new", "expected"), [
    ("engine/store.py", "_canonical_live_path()", "_unprotected_path()", "live store isolation missing"),
    ("session_card.py", "built = dict(stored)", "built = copy.deepcopy(stored)", "stored card recursive copying"),
    ("engine/meta/closes.py", "result = dict(assessment)", "result = copy.deepcopy(assessment)",
     "close projection recursive copying"),
    ("engine/meta/closes.py", "AND last_error = 'host_unreachable'",
     "AND last_error IN ('host_unreachable','witness_missing')", "session witness poisons host durability"),
    ("engine/meta/closes.py", 'row["last_error"] == "host_unreachable"',
     'row["last_error"] in ("host_unreachable", "witness_missing")', "session witness poisons runtime dispatch"),
    ("oc_allocator_price.py", 'multipliers.get(key)', 'multipliers.get(str(key).rpartition("|")[0])',
     "packed allocator shim in oc_allocator_price.py"),
    ("oc_preflight.py", "import model_catalog", 'import model_catalog\nVARIANTS = ("high",)', "local effort registry"),
    ("oc_preflight.py", "model_catalog.canonical_efforts()", '("high",)',
     "preflight bypasses the model effort registry"),
    ("agent_catalog.py", "prompt_composer.LEAK_RE.search(body)", "local_marker_search(body)",
     "prompt marker checks do not share one owner"),
    ("prompt_composer.py", 'LEAK_RE.search(result["text"])', 'local_marker_search(result["text"])',
     "prompt marker checks do not share one owner"),
    ("oc_receipt.py", "str(os.getpid())", '"inherited"', "receipt process ownership missing"),
    ("oc.sh", "unset OC_RECEIPT_FILE OC_RECEIPT_PID", "unset OC_RECEIPT_FILE",
     "launcher receipt custody missing in oc.sh"),
    ("oc.sh", 'export OC_RECEIPT_PID="$BASHPID"', 'export OC_RECEIPT_PID="$$"',
     "non-exec launcher receipt owner missing"),
    ("run_tests.sh", "export OC_TEST_ISOLATION=1", "unset OC_TEST_ISOLATION",
     "test runner private store isolation missing"),
    ("run_tests.sh", 'export OC_ENGINE_DIR="$run/engine-isolated"', "unset OC_ENGINE_DIR",
     "test runner private store isolation missing"),
])
def test_core_guard_detects_planted_violations(path, old, new, expected):
    sources = {p: (SCRIPTS / p).read_text() for p in FILES}
    assert old in sources[path]
    # The helper name appears in its definition too; replace the call and all occurrences deliberately.
    sources[path] = sources[path].replace(old, new)
    assert expected in violations(sources)
