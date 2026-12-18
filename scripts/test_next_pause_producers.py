"""Delivery policy regressions for producers that must use Mail's steering default."""
from __future__ import annotations

import ast
from pathlib import Path

import pytest


SCRIPTS = Path(__file__).resolve().parent


@pytest.mark.parametrize(
    "relative_path",
    [
        "oc_claude.py",
        "oc_desk.py",
        "oc_delete_guard.py",
        "oc_login_watch.py",
        "oc_seat.py",
        "engine/desk/store.py",
        "engine/state/sessions.py",
    ],
)
def test_ordinary_producers_do_not_force_turn_boundary_delivery(relative_path: str) -> None:
    """An ordinary producer cannot silently substitute queue for the owner default."""
    tree = ast.parse((SCRIPTS / relative_path).read_text(encoding="utf-8"))
    forced = [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and any(
            keyword.arg == "delivery"
            and isinstance(keyword.value, ast.Constant)
            and keyword.value.value == "queue"
            for keyword in node.keywords
        )
    ]
    assert forced == [], f"{relative_path} forces queued delivery at lines {forced}"


def test_cache_warming_keeps_its_explicit_queue_choice() -> None:
    """A cache-only ACK must not steer a session away from real work."""
    tree = ast.parse((SCRIPTS / "oc_base_warm.py").read_text(encoding="utf-8"))
    warming_calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and any(
            keyword.arg == "act"
            and isinstance(keyword.value, ast.Constant)
            and keyword.value.value == "warm_prompt"
            for keyword in node.keywords
        )
    ]
    assert len(warming_calls) == 1
    assert any(
        keyword.arg == "delivery"
        and isinstance(keyword.value, ast.Constant)
        and keyword.value.value == "queue"
        for keyword in warming_calls[0].keywords
    )
