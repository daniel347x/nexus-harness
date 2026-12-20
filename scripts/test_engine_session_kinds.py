"""Offline unit tests for the reloadable `session_kinds` birth-vocabulary catalog (Unit 2 K2b)."""
from __future__ import annotations

import ast
import importlib
import inspect
import os
from pathlib import Path
import subprocess
import sys
from types import MappingProxyType

import pytest


ROOT = Path(__file__).resolve().parents[1]


def registry():
    return importlib.import_module("session_kinds")


def catalog(tmp_path, text=None):
    path = tmp_path / "session_kinds.toml"
    path.write_text(
        text if text is not None else registry().DEFAULT_PATH.read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    return path


def test_catalog_contains_exact_initial_kinds_and_valid_default_rows():
    sk = registry()
    rows = sk.list_kinds()
    assert [row.name for row in rows] == [
        "conductor", "conductor_fork", "manager", "manager_fork", "standing", "seat", "helper", "seat_fork",
        "warm", "desk", "proxy", "claim-writer", "engine-daily", "boom", "finder", "desk_report", "probe",
    ]
    assert all(row.lifetime_class in sk.LIFETIME_CLASSES and row.accounting_owner.strip() for row in rows)
    assert all(
        row.default_row is None
        or (isinstance(row.default_row, str) and row.default_row.strip() == row.default_row and bool(row.default_row))
        for row in rows
    )
    assert sk.get_kind("standing").default_row is None
    assert sk.get_kind("seat").default_row is None
    assert sk.get_kind("proxy").default_row == "MGR_TOOL.desk"
    assert sk.get_kind("conductor_fork").is_conductor and sk.get_kind("conductor_fork").is_fork
    assert sk.get_kind("manager_fork").lifetime_class == "job"
    assert "oc_stamp" not in sys.modules


def test_session_kinds_has_zero_oc_stamp_import_and_loads_in_fresh_process():
    sk = registry()
    tree = ast.parse(inspect.getsource(sk))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            assert all(alias.name != "oc_stamp" for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.module != "oc_stamp"

    code = (
        "import sys; sys.path.insert(0, sys.argv[1]); "
        "import session_kinds; "
        "cat = session_kinds.catalog(); "
        "assert 'oc_stamp' not in sys.modules; "
        "assert session_kinds.get_kind('manager').lifetime_class == 'manager'; "
        "assert len(session_kinds.list_kinds()) == len(cat); "
        "assert session_kinds.accounting_owner('helper', program='[ap:ABC123]') == '[ap:ABC123]'; "
        "assert session_kinds.has_trait('seat', 'is_seat') is True"
    )
    answer = subprocess.run(
        [sys.executable, "-c", code, str(ROOT / "scripts")],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert answer.returncode == 0, answer.stderr


@pytest.mark.parametrize("extra", [
    'unknown = "value"',
    'lifetime_class = "bogus"',
    'default_row = ""',
    'default_row = "   "',
    'default_row = " MGR_TOOL "',
    "default_row = 42",
    "default_row = true",
    'accounting_owner = ""',
    'accounting_owner = "   "',
    'description = ""',
    'is_work = "yes"',
])
def test_catalog_rejects_invalid_schema(tmp_path, extra):
    sk = registry()
    values = {"lifetime_class": '"job"', "accounting_owner": '"test"', "description": '"A test kind."'}
    key, value = extra.split(" = ", 1)
    values[key] = value
    path = catalog(
        tmp_path,
        "list_version = 1\n[kinds.test]\n"
        + "\n".join(f"{k} = {v}" for k, v in values.items())
        + "\n",
    )
    with pytest.raises(sk.InvalidSessionKindsConfig):
        sk.list_kinds(path=path)


def test_catalog_accepts_any_non_empty_trimmed_default_row(tmp_path):
    sk = registry()
    path = catalog(
        tmp_path,
        'list_version = 1\n[kinds.custom]\nlifetime_class = "job"\n'
        'accounting_owner = "custom"\ndefault_row = "CUSTOM.row"\n'
        'description = "Custom non-empty trimmed default_row."\n',
    )
    assert sk.get_kind("custom", path=path).default_row == "CUSTOM.row"


@pytest.mark.parametrize("text", [
    "list_version = 2\n[kinds.test]\n",
    "list_version = 1\nkinds = []\n",
    "list_version = 1\n[kinds.test\n",
    "list_version = 1\n[kinds]\n",
])
def test_catalog_rejects_malformed_document(tmp_path, text):
    sk = registry()
    with pytest.raises(sk.InvalidSessionKindsConfig):
        sk.list_kinds(path=catalog(tmp_path, text))


def test_live_reload_sees_one_new_row_without_restart(tmp_path):
    sk = registry()
    path = catalog(tmp_path)
    before = sk.list_kinds(path=path)
    with path.open("a", encoding="utf-8") as stream:
        stream.write(
            '\n[kinds.witness_trial]\nlifetime_class = "job"\naccounting_owner = "witness"\n'
            'default_row = "MGR_TOOL"\ndescription = "A temporary witness kind."\n'
        )
    assert sk.get_kind("witness_trial", path=path).accounting_owner == "witness"
    assert len(sk.list_kinds(path=path)) == len(before) + 1
    assert all(row.lifetime_class == "job" for row in sk.list_kinds(lifetime_class="job", path=path))
    with pytest.raises(ValueError):
        sk.list_kinds(lifetime_class="bogus", path=path)
    with pytest.raises(sk.UnknownSessionKind, match="unknown session kind"):
        sk.get_kind("missing", path=path)


def test_reload_cache_keys_resolved_path_nanosecond_mtime_and_size(tmp_path):
    sk = registry()
    text = (
        'list_version = 1\n[kinds.test]\nlifetime_class = "job"\naccounting_owner = "one"\n'
        'description = "A test kind."\n'
    )
    first = catalog(tmp_path, text)
    second = tmp_path / "second.toml"
    second.write_text(text.replace('"one"', '"two"'), encoding="utf-8")
    stamp = first.stat()
    os.utime(second, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert first.stat().st_size == second.stat().st_size
    assert sk.get_kind("test", path=first).accounting_owner == "one"
    assert sk.get_kind("test", path=second).accounting_owner == "two"
    second.write_text(text.replace('"one"', '"six"'), encoding="utf-8")
    os.utime(second, ns=(stamp.st_atime_ns, stamp.st_mtime_ns + 1_000_000))
    assert sk.get_kind("test", path=second).accounting_owner == "six"
    assert sk.get_kind("test", path=first.parent / "." / first.name).accounting_owner == "one"


@pytest.mark.parametrize("kind,kw,owner", [
    ("helper", {"program": "ap:abc123", "parent_owner": "desk"}, "[ap:ABC123]"),
    ("standing", {"program": "ABC123", "standing_role": "inbox"}, "[ap:ABC123]"),
    ("standing", {"standing_role": " inbox "}, "standing:inbox"),
    ("helper", {"parent_owner": " memory "}, "memory"),
    ("seat_fork", {"parent_owner": " desk "}, "desk"),
    ("seat", {"parent_owner": "desk"}, "manager"),
    ("manager_fork", {"parent_owner": "desk"}, "manager"),
    ("helper", {"program": " ", "parent_owner": " "}, "manager"),
    ("probe", {}, "probe"),
])
def test_accounting_owner_precedence(kind, kw, owner):
    assert registry().accounting_owner(kind, **kw) == owner


def test_unknown_legacy_traits_are_false():
    sk = registry()
    for kind in (None, "fork", "external"):
        assert not any(sk.has_trait(kind, trait) for trait in sk.TRAITS)
    assert sk.has_trait("seat_fork", "is_seat")
    with pytest.raises(ValueError):
        sk.has_trait("seat", "not_a_trait")


def _path_call_counts(monkeypatch):
    """Count Path.resolve()/Path.stat() calls so the /mnt/e 9P cost stays a measured contract."""
    counts = {"resolve": 0, "stat": 0}
    resolve, stat = Path.resolve, Path.stat

    def counting_resolve(self, *args, **kwargs):
        counts["resolve"] += 1
        return resolve(self, *args, **kwargs)

    def counting_stat(self, *args, **kwargs):
        counts["stat"] += 1
        return stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", counting_resolve)
    monkeypatch.setattr(Path, "stat", counting_stat)
    return counts


def test_catalog_is_one_immutable_mappingproxy_over_the_single_cache(tmp_path):
    sk = registry()
    path = catalog(tmp_path)
    first = sk.catalog(path=path)
    assert isinstance(first, MappingProxyType)
    assert sk._cache[1] is first
    with pytest.raises(TypeError):
        first["witness_trial"] = None
    with path.open("a", encoding="utf-8") as stream:
        stream.write(
            '\n[kinds.witness_trial]\nlifetime_class = "job"\naccounting_owner = "witness"\n'
            'description = "A temporary witness kind."\n'
        )
    second = sk.catalog(path=path)
    assert second is not first and "witness_trial" in second
    assert sk._cache[1] is second
    with pytest.raises(TypeError):
        second["witness_trial"] = None


def test_default_path_catalog_skips_resolve_and_takes_one_stat(monkeypatch):
    sk = registry()
    warm = sk.catalog()
    counts = _path_call_counts(monkeypatch)
    assert sk.catalog() is warm
    assert counts == {"resolve": 0, "stat": 1}


def test_explicit_and_monkeypatched_paths_resolve_fresh(monkeypatch, tmp_path):
    sk = registry()
    path = catalog(tmp_path)
    counts = _path_call_counts(monkeypatch)
    sk.catalog(path=path)
    assert counts["resolve"] >= 1 and counts["stat"] >= 1
    counts.update(resolve=0, stat=0)
    monkeypatch.setattr(sk, "DEFAULT_PATH", path)
    sk.catalog()
    assert counts["resolve"] >= 1 and counts["stat"] >= 1


def test_has_trait_with_a_hoisted_catalog_takes_no_stat(monkeypatch):
    sk = registry()
    hoisted = sk.catalog()
    counts = _path_call_counts(monkeypatch)
    assert sk.has_trait("seat", "is_seat", catalog=hoisted) is True
    assert sk.has_trait("conductor", "is_work", catalog=hoisted) is False
    assert sk.has_trait(None, "is_work", catalog=hoisted) is False
    assert sk.has_trait("legacy-fork", "is_work", catalog=hoisted) is False
    assert counts == {"resolve": 0, "stat": 0}
    with pytest.raises(ValueError):
        sk.has_trait("seat", "not_a_trait", catalog=hoisted)


def test_numeric_program_ap_core_is_a_valid_accounting_owner():
    """WO-4/F4: the bare-core gate uses `text == text.upper()`, so a digit-only six-character core stays an AP."""
    from session_kinds import _program_ap

    assert _program_ap("123456") == "[ap:123456]"
    assert _program_ap("[ap:123456]") == "[ap:123456]"
    assert _program_ap("12345a") is None
    assert _program_ap("allocator") is None
