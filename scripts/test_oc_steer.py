"""Unit U06-L2 tests for oc_steer: positional manager/role:primary/role:inbox -> run_manager,
unified Seats.resolve for socket:/program:/--sid, Desk-408 per-lap + pre-admission re-resolution
in claude_queue & agy_queue, _reply_hint formatting, and reusable canonical address printing.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace as NS

import pytest

import oc_agy
import oc_claude
import oc_steer
from engine.seats import ResolveStatus, address as addr_mod

PROG = "[ap:PROG01]"
SOCK = "[ap:SOCK01]"
COND1 = "cc-c0000000-0000-4000-8000-000000000001"
COND2 = "cc-c0000000-0000-4000-8000-000000000002"
AGY1 = "agy-a0000000-0000-4000-8000-000000000001"
AGY2 = "agy-a0000000-0000-4000-8000-000000000002"


def test_u06_reply_hint_formats_canonical_addresses():
    assert oc_steer._reply_hint("socket:[ap:SOCK01]") == 'oc.sh steer "socket:[ap:SOCK01]"'
    assert oc_steer._reply_hint("program:[ap:PROG01]") == 'oc.sh steer "program:[ap:PROG01]"'
    assert oc_steer._reply_hint("role:allocator") == 'oc.sh steer "role:allocator"'
    assert oc_steer._reply_hint("session:cc-1234") == 'oc.sh steer "session:cc-1234"'
    assert oc_steer._reply_hint("oc.sh steer --manager") == "oc.sh steer --manager"
    assert oc_steer._reply_hint(None) is None


@pytest.mark.parametrize("positional, expected_handle", [
    ("manager", "current"),
    ("role:primary", "primary"),
    ("primary", "primary"),
    ("role:inbox", "inbox"),
    ("inbox", "inbox"),
])
def test_u06_positional_manager_and_roles_route_to_run_manager(tmp_path, monkeypatch, positional, expected_handle):
    msg = tmp_path / "m.txt"
    msg.write_text("Need Manager input.", encoding="utf-8")
    seen = []

    async def fake_run_manager(args, text, handle, **kw):
        seen.append((handle, text))
        return 0

    def must_not_run_standing(*a, **k):
        raise AssertionError("positional Manager address must enter run_manager, never run_standing!")

    monkeypatch.setattr(oc_steer, "identify", lambda: {"conversation": None, "backend": None, "manager": None, "numbers": [], "kind": "unknown"})
    monkeypatch.setattr(oc_steer, "run_manager", fake_run_manager)
    monkeypatch.setattr(oc_steer, "run_standing", must_not_run_standing)

    ns = oc_steer.build_parser().parse_args([positional, "--asks", "--file", str(msg)])
    rc = asyncio.run(oc_steer.run(ns))
    assert rc == 0
    assert seen == [(expected_handle, "Need Manager input.")]


def test_u06_wiohdg_trimmed_receipt_keeps_canonical_address_and_omits_echo(capsys):
    """Keep-both invariant: WIOHDG W1 C2 trimmed receipt (no bars/echo/quota) AND U06-L2 canonical address."""
    oc_steer._print_steer_header(
        f"{PROG}-002", COND1, "Dan rules · relayed by Manager-Session-300",
        canonical=f"program:{PROG}", dry_run=False, status="idle", message="Secret echo body.",
        record_preview=f"in {PROG}",
    )
    live_out = capsys.readouterr().out
    assert f"STEER → {PROG}-002 ({COND1}) · Dan rules · relayed by Manager-Session-300" in live_out
    assert f"  address: program:{PROG}" in live_out
    assert "Secret echo body." not in live_out and "=" * 10 not in live_out and "-" * 10 not in live_out

    oc_steer._print_steer_header(
        f"{PROG}-002", COND1, "Dan rules · relayed by Manager-Session-300",
        canonical=f"program:{PROG}", dry_run=True, status="idle", message="Dry preview body.",
        record_preview=f"in {PROG}",
    )
    dry_out = capsys.readouterr().out
    assert f"  address: program:{PROG}" in dry_out
    assert "Dry preview body." in dry_out and "status: idle" in dry_out and f"record: in {PROG}" in dry_out
    assert "=" * 10 not in dry_out and "-" * 10 not in dry_out


def test_u06_l3_fork_prompt_and_standing_lines_advertise_reusable_role_addresses():
    import oc_allocator_agent
    import oc_inbox_agent
    import oc_managers
    import oc_seat

    prompt = oc_seat.launch_doctrine(sid="cc-fork", session="360", title="Test", forklift=False, bell="auto")
    assert "oc.sh ask allocator --when-idle 300 --max 540" in prompt
    assert "oc.sh ask ‹its id›" not in prompt

    alloc_line = oc_allocator_agent.line({
        "status": "covering", "title": "Allocator-012", "session": "cc-alloc12",
        "page": "[ap:ALLOC1]", "reason": "ok", "host": "alive",
    })
    assert "Allocator-012 (role:allocator)" in alloc_line

    inbox_line = oc_inbox_agent.line({
        "status": "covering", "title": "Inbox-009", "session": "ses_inbx9",
        "page": "[ap:INBX09]", "reason": "ok", "host": None,
    })
    assert "Inbox-009 (role:inbox)" in inbox_line

    rendered = oc_managers.render({
        "sessions": [], "notes": [],
        "caller": {"conversation": None, "backend": None, "manager": None, "numbers": []},
        "programs_ask": {"kind": "primary", "id": None, "why": "none"},
        "watch": {"kind": "none", "id": None, "health": "unknown", "covering": False, "reason": "none"},
        "allocator": {"status": "covering", "title": "Allocator-012", "session": "cc-alloc12", "reason": "ok"},
        "inbox_agent": {"status": "covering", "title": "Inbox-009", "session": "ses_inbx9", "reason": "ok"},
        "standing": {"roles": {"custom": {"state": "covering", "title": "Custom-001", "session": "cc-c1", "reason": "ok"}}},
    })
    assert "Allocator: covering · Allocator-012 (role:allocator)" in rendered
    assert "Inbox: covering · Inbox-009 (role:inbox)" in rendered
    assert "Custom: covering · Custom-001 (role:custom)" in rendered
