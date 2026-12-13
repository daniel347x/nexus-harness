"""W5-B.8 landed core fences; caller-cutover fences join this file when that range lands."""
import ast
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent
FILES = ("engine/store.py", "engine/meta/closes.py", "session_card.py", "oc_receipt.py", "oc_preflight.py",
         "oc_allocator_demand.py", "oc_allocator_plan.py", "allocator_stability/oracle.py",
         "oc_allocator_loop.py", "oc_allocator_price.py", "oc.sh", "oc_seat.sh", "restart_oc_server.sh")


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
        if any(token in text for token in ('rpartition("|")', 'partition("|")', "_price_entry(", "_price_parts(",
                                           "_split_pair(", "_seat_account(", "_typed_prices(", "_price_cells(")):
            errors.append(f"packed allocator shim in {path}")
    if "VARIANTS =" in sources["oc_preflight.py"]:
        errors.append("local effort registry")
    receipt = body(sources["oc_receipt.py"], "_env_receipt_file")
    if not all(token in receipt for token in ("OC_RECEIPT_PID", "str(os.getpid())", "return None")):
        errors.append("receipt process ownership missing")
    for path in ("oc.sh", "oc_seat.sh", "restart_oc_server.sh"):
        if 'OC_RECEIPT_PID="$$"' not in sources[path] or "unset OC_RECEIPT_FILE OC_RECEIPT_PID" not in sources[path]:
            errors.append(f"launcher receipt custody missing in {path}")
    return errors


def test_landed_core_has_no_retired_paths():
    assert violations({path: (SCRIPTS / path).read_text() for path in FILES}) == []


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
    ("oc_receipt.py", "str(os.getpid())", '"inherited"', "receipt process ownership missing"),
    ("oc.sh", "unset OC_RECEIPT_FILE OC_RECEIPT_PID", "unset OC_RECEIPT_FILE",
     "launcher receipt custody missing in oc.sh"),
])
def test_core_guard_detects_planted_violations(path, old, new, expected):
    sources = {p: (SCRIPTS / p).read_text() for p in FILES}
    assert old in sources[path]
    # The helper name appears in its definition too; replace the call and all occurrences deliberately.
    sources[path] = sources[path].replace(old, new)
    assert expected in violations(sources)
