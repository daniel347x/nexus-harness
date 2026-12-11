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


def test_wo9_resend_and_about_follow_state_distinct_rules(tmp_path, monkeypatch, capsys):
    """WO-9: pending/delivering reuse the row, uncertain/held refuse implicitly and resolve explicitly, delivered
    inserts exactly one repeat row pointing at the prior id."""
    import json

    from test_w2b_steer_ask_dr015 import DR, WORKER, cli_world, steer

    with cli_world(tmp_path, monkeypatch) as w:
        w.body.write_text("A WO-9 state-distinct probe.", encoding="utf-8")
        assert steer(w, "--rules", "--about", DR) == 0
        first = dict(w.store.read("SELECT * FROM msg_messages WHERE about=? ORDER BY id", (DR,))[0])
        count = 1
        for state in ("pending", "delivering"):
            with w.store.write("msg") as tx:
                tx.execute("UPDATE msg_messages SET state=? WHERE id=?", (state, first["id"]))
            before = dict(w.store.read("SELECT * FROM msg_messages WHERE id=?", (first["id"],))[0])
            for flags in [("--about", DR), ("--resend", f"M-{first['id']}"), ("--resend", DR),
                          ("--resend", first["key"])]:
                capsys.readouterr()
                assert steer(w, "--rules", *flags) == 0
                assert f"M-{first['id']}" in capsys.readouterr().out
                assert dict(w.store.read("SELECT * FROM msg_messages WHERE id=?", (first["id"],))[0]) == before
                assert w.store.read("SELECT COUNT(*) FROM msg_messages")[0][0] == count
        for state in ("uncertain", "held"):
            w.mail.settle(first["id"], attempt_id=None, state=state, why=f"WO-9 local {state}")
            before = dict(w.store.read("SELECT * FROM msg_messages WHERE id=?", (first["id"],))[0])
            capsys.readouterr()
            assert steer(w, "--rules", "--about", DR) == 2
            refusal = "".join(capsys.readouterr())
            assert f"M-{first['id']}" in refusal and "--resend" in refusal
            assert dict(w.store.read("SELECT * FROM msg_messages WHERE id=?", (first["id"],))[0]) == before
            assert w.store.read("SELECT COUNT(*) FROM msg_messages")[0][0] == count
            event_id = w.store.read("SELECT COALESCE(MAX(id),0) FROM engine_events")[0][0]
            capsys.readouterr()
            assert steer(w, "--rules", "--resend", f"M-{first['id']}") == 0
            assert f"M-{first['id']}" in capsys.readouterr().out
            resolved = dict(w.store.read("SELECT * FROM msg_messages WHERE id=?", (first["id"],))[0])
            assert (resolved["state"], resolved["key"]) == ("pending", first["key"])
            events = w.store.read(
                "SELECT body FROM engine_events WHERE id>? AND kind='mail.resolved' AND subject=? ORDER BY id",
                (event_id, f"M-{first['id']}"))
            assert events and json.loads(events[-1]["body"])["as_state"] == "send"
        w.mail.settle(first["id"], attempt_id=None, state="delivered", delivered_to=WORKER)
        capsys.readouterr()
        assert steer(w, "--rules", "--resend", f"M-{first['id']}") == 0
        assert "committed to Mail" in capsys.readouterr().out
        newest = dict(w.store.read("SELECT * FROM msg_messages ORDER BY id DESC LIMIT 1")[0])
        assert newest["repeats"] == first["id"] and newest["key"].startswith(f"repeat:M-{first['id']}:")
        assert (newest["about"], newest["recipient"]) == (DR, first["recipient"])
        assert dict(w.store.read("SELECT * FROM msg_messages WHERE id=?", (first["id"],))[0])["state"] == "delivered"


def test_wo10_dry_run_never_enqueues_records_or_admits_across_all_routes(tmp_path, monkeypatch, capsys):
    """WO-10: --dry-run previews the program, --sid, Manager and inbox routes with zero commits or captures."""
    from test_w2b_steer_ask_dr015 import PROGRAM, WORKER, cli_world

    with cli_world(tmp_path, monkeypatch) as w:
        w.body.write_text("Preview only: nothing may be admitted.", encoding="utf-8")
        text = w.body.read_text()

        async def manager_record_home(state, target):
            return "local-manager-dock", "Local Manager Dock"

        monkeypatch.setattr(oc_steer, "manager_record_home", manager_record_home)
        for argv in ([PROGRAM, "--dry-run", "--record", "--file", str(w.body)],
                     [PROGRAM, "--sid", WORKER, "--dry-run", "--record", "--file", str(w.body)]):
            capsys.readouterr()
            args = oc_steer.build_parser().parse_args(argv)
            assert asyncio.run(oc_steer.run(args)) == 0
            assert "DRY RUN" in capsys.readouterr().out
        for role in ("primary", "inbox"):
            capsys.readouterr()
            args = oc_steer.build_parser().parse_args(
                ["--manager", role, "--asks", "--dry-run", "--record", "--file", str(w.body)])
            assert asyncio.run(oc_steer.run_manager(args, text, role, who=w.identity)) == 0
            assert "DRY RUN" in capsys.readouterr().out
        assert not w.store.read("SELECT * FROM msg_messages")
        assert w.captures == []
        assert not w.native.calls


def test_wo11_mail_identity_writes_canonical_sender_and_sender_session(tmp_path, monkeypatch):
    """WO-11: every actor kind writes a canonical routable sender, and the Mail row carries sender_session."""
    from engine.msg.vocab import parse_recipient
    from test_w2b_steer_ask_dr015 import (
        CONDUCTOR, INBOX, MANAGER, PROGRAM, SENDER_MANAGER, SOCKET, WORKER, cli_world, steer,
    )

    def identity(who, **flags):
        base = dict(rules=False, under=None, relay=None, desk=None, engine=None, tripwire=False)
        base.update(flags)
        return oc_steer._mail_identity(NS(**base), who, None, allocator=bool(flags.get("allocator")))

    cases = [
        ({"kind": "worker"}, {"allocator": True}, "role:allocator"),
        ({"kind": "worker"}, {"engine": "Engine-001"}, "engine"),
        ({"kind": "worker"}, {"desk": "111"}, "desk"),
        ({"kind": "manager", "conversation": MANAGER}, {}, "manager"),
        ({"kind": "inbox", "conversation": INBOX}, {}, "role:inbox"),
        ({"kind": "conductor", "program": PROGRAM, "conversation": CONDUCTOR}, {}, f"program:{PROGRAM}"),
        ({"kind": "worker", "reply": f"socket:{SOCKET}", "socket": SOCKET, "conversation": WORKER},
         {}, f"socket:{SOCKET}"),
        ({"kind": "helper", "conversation": WORKER}, {}, f"session:{WORKER}"),
    ]
    for who, flags, expected in cases:
        found = identity(dict(who), **flags)
        assert found["sender"] == expected, (who, flags, found)
        if expected not in ("engine", "desk", "dan"):
            assert parse_recipient(expected) == expected
    with cli_world(tmp_path, monkeypatch) as w:
        who = {"kind": "worker", "reply": f"socket:{SOCKET}", "socket": SOCKET, "conversation": WORKER}
        row = oc_steer._mail_commit(w.store, w.mail, recipient=f"session:{WORKER}", text="A WO-11 probe.",
                                    kind="steer", when="now", program=None, about=None, repeats=None,
                                    key="wo11:probe", identity=identity(who),
                                    sender_session=who["conversation"])
        stored = dict(w.store.read("SELECT sender, sender_session FROM msg_messages WHERE id=?", (row["id"],))[0])
        assert stored == {"sender": f"socket:{SOCKET}", "sender_session": WORKER}
        assert steer(w, "--asks") == 0
        cli_row = dict(w.store.read(
            "SELECT sender, sender_session FROM msg_messages WHERE key LIKE 'steer:%' ORDER BY id DESC LIMIT 1")[0])
        assert cli_row == {"sender": "manager", "sender_session": SENDER_MANAGER}
