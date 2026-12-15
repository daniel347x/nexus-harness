"""Verification that Unit 3 U3-P14 and U3-P15 deleted-whole modules are absent.

Zero live-store I/O, zero fake modules, zero timeouts.
"""
import ast
import importlib
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent

U3_P14_DELETED_PATHS = (
    "scripts/claude_headless/conductor_notice.py",
    "scripts/oc_claude_notices.py",
    "scripts/claude_headless/quota_wake.py",
    "scripts/claude_headless/catalog/__init__.py",
    "scripts/claude_headless/catalog/cards.py",
    "scripts/claude_headless/catalog/launch.py",
    "scripts/claude_headless/catalog/questions.py",
    "scripts/claude_headless/catalog/rules.py",
    "scripts/claude_headless/catalog/schema.py",
    "scripts/claude_headless/catalog/v1.py",
    "scripts/claude_headless/catalog/waits.py",
    "scripts/claude_headless/agy_shadow.py",
    "scripts/claude_headless/agy_observer_worker.py",
)

U3_P15_DELETED_PATHS = (
    "scripts/claude_headless/login_warnings.py",
    "scripts/claude_headless/observer_recovery.py",
    "scripts/claude_headless/observations.py",
    "scripts/claude_headless/agenda.py",
    "scripts/claude_headless/native_register.py",
    "scripts/claude_headless/delete_guard_review.py",
    "scripts/claude_headless/card_writer.py",
    "scripts/claude_headless/settlement.py",
    "scripts/claude_headless/collection.py",
    "scripts/claude_headless/collector.py",
    "scripts/claude_headless/call_timing.py",
    "scripts/claude_headless/fork_notice.py",
    "scripts/claude_headless/manager_notice.py",
    "scripts/claude_headless/context.py",
    "scripts/claude_headless/auth_witness.py",
    "scripts/claude_headless/agy_reads.py",
    "scripts/claude_headless/agy_control.py",
    "scripts/claude_headless/agy_lifecycle.py",
    "scripts/claude_headless/agy_context.py",
    "scripts/claude_headless/agy_delivery_evidence.py",
    "scripts/claude_headless/annual_enrollment.py",
)

DELETED_PATHS = U3_P14_DELETED_PATHS + U3_P15_DELETED_PATHS

DELETED_MODULES = (
    "claude_headless.conductor_notice",
    "oc_claude_notices",
    "claude_headless.quota_wake",
    "claude_headless.catalog",
    "claude_headless.catalog.cards",
    "claude_headless.catalog.launch",
    "claude_headless.catalog.questions",
    "claude_headless.catalog.rules",
    "claude_headless.catalog.schema",
    "claude_headless.catalog.v1",
    "claude_headless.catalog.waits",
    "claude_headless.agy_shadow",
    "claude_headless.agy_observer_worker",
    "claude_headless.login_warnings",
    "claude_headless.observer_recovery",
    "claude_headless.observations",
    "claude_headless.agenda",
    "claude_headless.native_register",
    "claude_headless.delete_guard_review",
    "claude_headless.card_writer",
    "claude_headless.settlement",
    "claude_headless.collection",
    "claude_headless.collector",
    "claude_headless.call_timing",
    "claude_headless.fork_notice",
    "claude_headless.manager_notice",
    "claude_headless.context",
    "claude_headless.auth_witness",
    "claude_headless.agy_reads",
    "claude_headless.agy_control",
    "claude_headless.agy_lifecycle",
    "claude_headless.agy_context",
    "claude_headless.agy_delivery_evidence",
    "claude_headless.annual_enrollment",
)

KEPT_CLAUDE_HEADLESS_MODULES = (
    "claude_headless",
    "claude_headless.store",
    "claude_headless.host",
    "claude_headless.antigravity",
    "claude_headless.adoption",
    "claude_headless.channels",
    "claude_headless.close_task",
    "claude_headless.census",
    "claude_headless.errors",
    "claude_headless.host_enums",
    "claude_headless.agy_result_codec",
)

KEPT_AST_CHECK_PATHS = (
    "scripts/claude_headless/__init__.py",
    "scripts/claude_headless/store.py",
    "scripts/claude_headless/host.py",
    "scripts/claude_headless/antigravity.py",
    "scripts/claude_headless/adoption.py",
    "scripts/claude_headless/channels.py",
    "scripts/claude_headless/close_task.py",
    "scripts/claude_headless/census.py",
    "scripts/claude_headless/errors.py",
    "scripts/claude_headless/host_enums.py",
    "scripts/claude_headless/agy_result_codec.py",
    "scripts/oc_backend.py",
    "scripts/conftest.py",
)

_DELETED_MODULE_SET = frozenset(DELETED_MODULES) | frozenset(
    f"scripts.{mod}" for mod in DELETED_MODULES
)
_DELETED_CLAUDE_HEADLESS_SUBMODULES = frozenset(
    mod.split(".", 1)[1].split(".", 1)[0]
    for mod in DELETED_MODULES
    if mod.startswith("claude_headless.")
)


def _matches_deleted(name: str) -> bool:
    return any(
        name == deleted or name.startswith(f"{deleted}.")
        for deleted in _DELETED_MODULE_SET
    )


def _find_deleted_imports(rel: str) -> list[tuple[int, str]]:
    path = REPO / rel
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
    in_claude_headless = rel.startswith("scripts/claude_headless/")
    hits: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if _matches_deleted(alias.name):
                    hits.append((node.lineno, f"import {alias.name}"))
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if node.level > 0 and in_claude_headless:
                if node.level == 1:
                    if mod:
                        full = f"claude_headless.{mod}"
                        if _matches_deleted(full):
                            hits.append((node.lineno, f"from .{mod} import ..."))
                    else:
                        for alias in node.names:
                            if alias.name in _DELETED_CLAUDE_HEADLESS_SUBMODULES:
                                hits.append((node.lineno, f"from . import {alias.name}"))
                elif node.level == 2:
                    if mod:
                        if _matches_deleted(mod):
                            hits.append((node.lineno, f"from ..{mod} import ..."))
                    else:
                        for alias in node.names:
                            if _matches_deleted(alias.name):
                                hits.append((node.lineno, f"from .. import {alias.name}"))
            else:
                if mod and _matches_deleted(mod):
                    hits.append((node.lineno, f"from {mod} import ..."))
                elif mod in ("claude_headless", "scripts.claude_headless"):
                    for alias in node.names:
                        if alias.name in _DELETED_CLAUDE_HEADLESS_SUBMODULES:
                            hits.append((node.lineno, f"from {mod} import {alias.name}"))
                elif mod == "scripts":
                    for alias in node.names:
                        if _matches_deleted(alias.name):
                            hits.append((node.lineno, f"from scripts import {alias.name}"))
    return hits


def test_u3_p14_p15_deleted_files_absent():
    assert len(DELETED_PATHS) == 34
    present = [rel for rel in DELETED_PATHS if (REPO / rel).exists()]
    assert present == [], f"deleted-whole files still present: {present}"
    assert not (REPO / "scripts/claude_headless/catalog").exists()


def test_u3_p14_p15_deleted_modules_raise_module_not_found():
    assert len(DELETED_MODULES) == 34
    for mod in DELETED_MODULES:
        with pytest.raises(ModuleNotFoundError):
            importlib.import_module(mod)


def test_kept_claude_headless_core_modules_import_cleanly():
    for mod in KEPT_CLAUDE_HEADLESS_MODULES:
        loaded = importlib.import_module(mod)
        assert loaded is not None


def test_kept_core_and_conftest_ast_zero_deleted_imports():
    offenders: dict[str, list[tuple[int, str]]] = {}
    for rel in KEPT_AST_CHECK_PATHS:
        hits = _find_deleted_imports(rel)
        if hits:
            offenders[rel] = hits
    assert offenders == {}, f"kept modules still import deleted U3-P14/U3-P15 modules: {offenders}"
