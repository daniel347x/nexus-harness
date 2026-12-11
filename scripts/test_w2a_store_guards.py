"""Immutable W2-A T1 guard acceptance for P1, without importing unbuilt P2 through P7.

Existing guard entry points are tested by planted source trees. The contract does
not name a new SQL scanner function, so its repository test is driven through the
project runner instead of requiring an invented production helper API.
"""
from __future__ import annotations

import ast
import os
from pathlib import Path
import shutil
import subprocess
import xml.etree.ElementTree as ET

import pytest

import test_engine_guards as guards


SCRIPTS = Path(__file__).resolve().parent
# W2-A's pair plus the locked W2-B, W3-A and W4-B additions at the Stage 1 join.
OUTBOX_UNION = frozenset({
    ("strand", "msg"), ("desk", "msg"), ("msg", "desk"), ("seats", "msg"),
    ("msg", "seats"), ("sb", "msg"), ("alloc", "msg"),
    ("dk", "msg"), ("dk", "desk"), ("desk", "dk"),
    ("prog", "msg"), ("prog", "seats"), ("prog", "dk"),
})


def _source_tree(tmp_path, package, statement):
    engine = tmp_path / "engine"
    path = engine / package / "planted.py"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"def planted(store, modules):\n    with store.write({statement}) as tx:\n        pass\n",
        encoding="utf-8",
    )
    return engine


def test_msg_and_strand_have_explicit_single_writer_owners():
    assert guards.OWNERS.get("msg") == "msg"
    assert guards.OWNERS.get("strand") == "strand"
    assert hasattr(guards, "OUTBOX_WRITES"), "P1 must declare the closed cross-module outbox allowlist"


@pytest.mark.parametrize("package,declaration", [
    ("msg", "'msg'"),
    ("strand", "'strand'"),
    ("strand", "('strand', 'msg')"),
    ("strand", "('msg', 'strand')"),
    ("strand", "['strand', 'msg']"),
    ("strand", "['strand', 'msg', 'msg']"),
    ("strand", "{'strand', 'msg'}"),
    ("msg", "('msg',)"),
    ("strand", "['strand']"),
    ("alloc", "('alloc', 'msg')"),
    ("desk", "('desk', 'msg')"),
    ("msg", "('msg', 'desk')"),
    ("prog", "('prog', 'msg')"),
    ("dk", "('dk', 'msg')"),
], ids=["message owner", "strand owner", "outbox tuple", "reversed outbox tuple",
        "outbox list", "deduplicated outbox list", "outbox set",
        "singleton tuple", "singleton list", "allocator outbox", "Desk outbox",
        "message Desk outbox", "program outbox", "Docket outbox"])
def test_foreign_writes_accepts_only_the_locked_owner_and_joined_outboxes(tmp_path, package, declaration):
    assert guards.OWNERS.get("msg") == "msg", "The new owners must exist even before their packages are built"
    assert guards.foreign_writes(_source_tree(tmp_path, package, declaration)) == []


@pytest.mark.parametrize("package,declaration", [
    ("msg", "'strand'"),
    ("strand", "'msg'"),
    ("msg", "'seats'"),
    ("strand", "'meta'"),
    ("seats", "('strand', 'msg')"),
    ("msg", "('strand', 'msg')"),
    ("strand", "('msg', 'desk')"),
    ("strand", "('strand', 'msg', 'desk')"),
    ("strand", "modules"),
    ("strand", "('strand', modules)"),
    ("strand", "tuple(['strand', 'msg'])"),
    ("strand", "[]"),
    ("strand", "['strand', 7]"),
    ("strand", "module=modules"),
], ids=["message steals strand", "strand omits itself", "message steals seats", "strand steals meta",
        "non-owner outbox", "wrong outbox owner", "missing caller module", "widened pair",
        "dynamic declaration", "dynamic member",
        "dynamic constructor", "empty declaration", "non-string member", "dynamic keyword declaration"])
def test_foreign_writes_rejects_undeclared_pairs_and_dynamic_declarations(tmp_path, package, declaration):
    found = guards.foreign_writes(_source_tree(tmp_path, package, declaration))
    assert found, f"The guard admitted {package} code declaring {declaration}"
    assert any(f"{package}/planted.py:" in str(item) for item in found)


def test_closed_outbox_allowlist_never_pre_authorizes_another_known_module_pair(tmp_path):
    """Only the locked joined outbox union may cross current module boundaries."""
    modules = ("engine", "seats", "meta", "sb", "desk", "alloc", "mark", "msg", "strand", "dk", "prog")
    for index, first in enumerate(modules):
        for second in modules[index + 1:]:
            for owner in (first, second):
                package = "switchboard" if owner == "sb" else owner
                declaration = repr((first, second))
                engine = _source_tree(tmp_path / f"{first}-{second}-{owner}", package, declaration)
                found = guards.foreign_writes(engine)
                extra = second if owner == first else first
                if (owner, extra) in OUTBOX_UNION:
                    assert found == []
                else:
                    assert found, f"The closed outbox guard admitted {owner}: {declaration}"


@pytest.mark.parametrize("line", [
    "import engine.msg",
    "import engine.strand",
    "from engine import msg",
    "from engine import strand",
    "from ..msg import Mail",
    "from ..strand import Strand",
], ids=["absolute message", "absolute strand", "from message", "from strand", "relative message", "relative strand"])
def test_seats_guard_preserves_the_message_and_strand_import_boundary(tmp_path, line):
    engine = tmp_path / "engine"
    seats = engine / "seats"
    seats.mkdir(parents=True)
    (seats / "planted.py").write_text(f"{line}\n", encoding="utf-8")
    found = guards.seats_imports_meta_or_switchboard(engine)
    assert found, f"Guard 2 admitted {line}"
    assert all(str(item).startswith("seats/planted.py:1 ") for item in found)


def _json_guard_test_names(source):
    """Discover a contract-named SQL guard by its code token, not an unpromised function name."""
    tree = ast.parse(source)
    definitions = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            definitions[node.name] = node
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name):
                    definitions[target.id] = node
    relevant = {
        name for name, node in definitions.items()
        if "json_extract" in name.lower() or any(
            isinstance(part, ast.Constant) and isinstance(part.value, str) and "json_extract" in part.value.lower()
            for part in ast.walk(node)
        )
    }
    while True:
        more = {
            name for name, node in definitions.items()
            if any(
                (isinstance(part, ast.Name) and part.id in relevant)
                or (isinstance(part, ast.Attribute) and part.attr in relevant)
                for part in ast.walk(node)
            )
        }
        if more <= relevant:
            break
        relevant |= more
    return sorted(name for name in relevant if name.startswith("test_") and isinstance(
        definitions[name], (ast.FunctionDef, ast.AsyncFunctionDef)
    ))


def _run_json_guard_probe(root, names, *, package=None):
    """Run only the real guard's own SQL checks in a private copied source tree."""
    scripts = root / "scripts"
    scripts.mkdir(parents=True)
    shutil.copytree(SCRIPTS / "engine", scripts / "engine", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copyfile(SCRIPTS / "test_engine_guards.py", scripts / "test_engine_guards.py")
    if package:
        target = scripts / "engine" / package / "p1_sql_violation.py"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            "SQL = \"CREATE INDEX msg_p1_bad_json ON msg_messages(json_extract(body, '$.state'))\"\n",
            encoding="utf-8",
        )
    # The copied guard resolves all paths relative to its own __file__. The
    # fixture root contains no live configuration or database.
    receipt = root / "guard-probe.xml"
    env = dict(os.environ, OC_ENGINE_SENDS="off", PYTHONDONTWRITEBYTECODE="1")
    call = subprocess.run(
        [
            "bash", str(SCRIPTS / "run_tests.sh"),
            *[f"{scripts / 'test_engine_guards.py'}::{name}" for name in names],
            f"--junitxml={receipt}",
        ],
        cwd=SCRIPTS.parent, env=env, capture_output=True, text=True, timeout=180,
    )
    assert receipt.is_file(), (call.returncode, call.stdout, call.stderr)
    xml = ET.parse(receipt).getroot()
    cases = list(xml.iter("testcase"))
    assert cases, (call.returncode, call.stdout, call.stderr)
    assert not any(case.find("error") is not None for case in cases), (call.stdout, call.stderr)
    assert not any(case.find("skipped") is not None for case in cases), (call.stdout, call.stderr)
    return call, cases


@pytest.mark.exclusive
def test_test_engine_guards_sql_json_extract_check_bites_in_both_packages(tmp_path):
    """P1's new SQL guard must exist, pass clean input and reject a real violation in either package."""
    source = (SCRIPTS / "test_engine_guards.py").read_text(encoding="utf-8")
    names = _json_guard_test_names(source)
    assert names, "P1 must add an executable json_extract guard to test_engine_guards.py"
    clean, clean_cases = _run_json_guard_probe(tmp_path / "clean", names)
    assert clean.returncode == 0, (clean.stdout, clean.stderr)
    assert not any(case.find("failure") is not None for case in clean_cases)
    for package in ("msg", "strand"):
        rejected, cases = _run_json_guard_probe(tmp_path / package, names, package=package)
        assert rejected.returncode == 1, (rejected.returncode, rejected.stdout, rejected.stderr)
        failures = [case.find("failure") for case in cases if case.find("failure") is not None]
        assert failures
        assert any(
            "p1_sql_violation.py" in (failure.text or "")
            for failure in failures
        ), "The failure must identify the planted SQL violation, not an unrelated guard failure"
