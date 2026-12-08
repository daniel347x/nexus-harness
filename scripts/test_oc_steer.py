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


def test_u06_socket_and_fallback_program_flag_route_through_seats_resolve(tmp_path, monkeypatch, capsys):
    msg = tmp_path / "m.txt"
    msg.write_text("Ruling for worker.", encoding="utf-8")
    seen_resolve = []
    sent_calls = []

    def fake_resolve(handle, *, fallback_program=None):
        seen_resolve.append((handle, fallback_program))
        return addr_mod.Resolved(
            handle, "program", target=PROG, status=ResolveStatus.LIVE, session=COND1,
            canonical=f"program:{PROG}", program=PROG,
            redirect_note=f"socket:{SOCK} has no live current worker (ended); routed to {PROG}'s current Conductor (-001).",
        )

    async def fake_run_claude(args, target, short, row, text, nnn, **kw):
        sent_calls.append((target["id"], target.get("canonical"), args.program))
        return 0

    monkeypatch.setattr(oc_steer, "identify", lambda: {"conversation": None, "backend": None, "manager": None, "numbers": [], "kind": "unknown"})
    monkeypatch.setattr(oc_steer, "manager_session_and_source", lambda a: ("300", "config"))
    monkeypatch.setattr(oc_steer, "verify_manager_session", lambda n, s: asyncio.sleep(0, result=(True, n)))
    monkeypatch.setattr(oc_steer, "_seats_resolve_fresh", fake_resolve)
    monkeypatch.setattr(oc_steer, "claude_target", lambda sid: {
        "id": sid, "backend": "claude", "title": "Cond 1", "host": NS(),
        "record": {"execution_id": sid, "role": "conductor", "program": PROG, "owner": "host"},
    })
    monkeypatch.setattr(oc_steer, "run_claude", fake_run_claude)

    ns = oc_steer.build_parser().parse_args([
        f"socket:{SOCK}", "--fallback-program", PROG, "--asks", "--file", str(msg),
    ])
    rc = asyncio.run(oc_steer.run(ns))
    assert rc == 0
    assert seen_resolve == [(f"socket:{SOCK}", PROG)]
    assert sent_calls == [(COND1, f"program:{PROG}", PROG)]
    out = capsys.readouterr().out
    assert "routed to" in out


def test_u06_desk408_claude_queue_reresolves_per_lap_and_switches_on_handover(monkeypatch):
    """Desk-408: claude_queue re-resolves logical target per lap; switches live on handover, refuses on retired."""
    busy_rec = {"execution_id": COND1, "role": "conductor", "owner": "host", "state": "ready",
                "generation": 1, "native_session_state": "running", "primary_turn_open": True}
    idle_rec = {"execution_id": COND2, "role": "conductor", "owner": "host", "state": "ready",
                "generation": 1, "native_session_state": "idle", "primary_turn_open": False}
    records = {COND1: busy_rec, COND2: idle_rec}
    host = NS(
        health={"implemented": ["steer"], "escalations_at_send": "recorded"},
        call=lambda m, **p: records[p["execution_id"]] if m == "state" else [],
    )
    laps = {"n": 0}

    def reresolve():
        laps["n"] += 1
        if laps["n"] == 1:
            return addr_mod.Resolved(f"program:{PROG}", "program", target=PROG, status=ResolveStatus.LIVE,
                                     session=COND1, canonical=f"program:{PROG}", program=PROG)
        return addr_mod.Resolved(f"program:{PROG}", "program", target=PROG, status=ResolveStatus.LIVE,
                                 session=COND2, canonical=f"program:{PROG}", program=PROG,
                                 redirect_note=f"handover to {COND2}")

    now = [0.0]
    lines = []
    got = oc_steer.claude_queue(
        host, COND1, deadline=60.0, out=lines.append, poll=1.0,
        sleep=lambda s: now.__setitem__(0, now[0] + 1.0), clock=lambda: now[0],
        reresolve=reresolve,
    )
    assert got is not None
    verdict, _reason, rec = got
    assert verdict == "open"
    assert rec["execution_id"] == COND2

    # When logical target becomes terminal non-live (no successor), refuses instead of hitting retired COND1!
    with pytest.raises(SystemExit, match="REFUSED"):
        oc_steer.claude_queue(
            host, COND1, deadline=60.0, out=lines.append, poll=1.0,
            sleep=lambda s: now.__setitem__(0, now[0] + 1.0), clock=lambda: now[0],
            reresolve=lambda: addr_mod.Resolved(f"program:{PROG}", "program", target=PROG,
                                                status=ResolveStatus.NOT_LIVE, reason="Conductor ended"),
        )


def test_u06_desk408_agy_queue_reresolves_per_lap_and_switches_on_handover(monkeypatch):
    """Desk-408: agy_queue re-resolves logical target per hold/lap; switches live on handover, refuses on retired."""
    from test_turn_end_on_card import phase_card

    base = {
        "backend": "antigravity", "role": "worker", "owner": "owned", "occupied": True,
        "durability": "verified", "state": "ready", "ready": True, "setup_complete": True,
        "choices": {"verified": True, "native_model_id": "gemini-4-neon-xhigh"},
        "generation": 1, "pending_inputs": [], "pending_message_uuids": [],
        "wake_pending": False, "native_retry_active": False,
        "tasks": {"coverage": "complete", "items": []},
        "labels": {"standing_role": "conductor"},
    }
    busy_rec = {**base, "execution_id": AGY1, "own_turn": "running", "active_response": "resp-1",
                "fully_idle": False, "phase": "running", "busy": True}
    idle_rec = {**base, "execution_id": AGY2, "own_turn": "idle", "active_response": None,
                "fully_idle": True, "phase": "done", "busy": False}
    records = {AGY1: busy_rec, AGY2: idle_rec}
    now = [0.0]

    class FakeAgyHost:
        health = {"antigravity_operations": ["send_only_if_idle", "card", "changes", "select", "state", "receipt"]}

        def _stored(self, eid):
            rec = records[eid]
            c = phase_card(rec["phase"], "neon", eid)
            c.update(generation=rec["generation"], version=1)
            return {**rec, "card1": c, "version": 1, "card_version": 1}

        def call(self, method, **params):
            from claude_headless import agy_reads
            assert method == "antigravity"
            op = params["operation"]
            if op == "card":
                eid = params["execution_id"]
                return {"card": self._stored(eid), "store": "fixture", "version": 1,
                        "card_version": 1, "writer": {"tick_age_ms": 1}}
            if op == "changes":
                now[0] += 1.0
                return {"rows": [], "store": "fixture", "version": 1,
                        "has_more": False, "writer": {"tick_age_ms": 1}}
            if op == "select":
                eid = params["value"]
                return {"rows": [agy_reads._record_fields(records[eid])] if eid in records else [], "has_more": False}
            if op == "state":
                eid = params["execution_id"]
                rec = records.get(eid)
                return None if rec is None else {**rec, "version": 1, "card_version": 1}
            if op == "receipt":
                return None
            raise AssertionError(f"unexpected call {method} {params}")

    host = FakeAgyHost()
    laps = {"n": 0}

    def reresolve():
        laps["n"] += 1
        if laps["n"] == 1:
            return addr_mod.Resolved(f"program:{PROG}", "program", target=PROG, status=ResolveStatus.LIVE,
                                     session=AGY1, canonical=f"program:{PROG}", program=PROG)
        return addr_mod.Resolved(f"program:{PROG}", "program", target=PROG, status=ResolveStatus.LIVE,
                                 session=AGY2, canonical=f"program:{PROG}", program=PROG,
                                 redirect_note=f"handover to {AGY2}")

    lines = []
    got = oc_steer.agy_queue(
        host, AGY1, deadline=60.0, out=lines.append, poll=1.0,
        clock=lambda: now[0], reresolve=reresolve,
    )
    assert got is not None
    verdict, _reason, rec = got
    assert verdict == "open"
    assert rec["execution_id"] == AGY2

    # When logical target becomes SEALED / NOT_LIVE during wait, refuses cleanly!
    with pytest.raises(SystemExit, match="REFUSED"):
        oc_steer.agy_queue(
            host, AGY1, deadline=60.0, out=lines.append, poll=1.0,
            clock=lambda: now[0],
            reresolve=lambda: addr_mod.Resolved(f"program:{PROG}", "program", target=PROG,
                                                status=ResolveStatus.SEALED, reason="program sealed"),
        )


def test_wo1_agy_queue_unknown_reresolve_holds_on_card_cursor_without_spinning():
    """WO-1 ([ap:76SOQ9] <- [ap:V14H35]/F1): UNKNOWN logical re-resolution holds on the target card's current
    store identity and version (never since=0 for a known card) and never re-resolves back to back."""
    from test_turn_end_on_card import phase_card

    base = {
        "backend": "antigravity", "role": "worker", "owner": "owned", "occupied": True,
        "durability": "verified", "state": "ready", "ready": True, "setup_complete": True,
        "choices": {"verified": True, "native_model_id": "gemini-4-neon-xhigh"},
        "generation": 1, "pending_inputs": [], "pending_message_uuids": [],
        "wake_pending": False, "native_retry_active": False,
        "tasks": {"coverage": "complete", "items": []},
        "labels": {"standing_role": "conductor"},
    }
    idle_rec = {**base, "execution_id": AGY1, "own_turn": "idle", "active_response": None,
                "fully_idle": True, "phase": "done", "busy": False}
    busy_rec = {**base, "execution_id": AGY1, "own_turn": "running", "active_response": "resp-1",
                "fully_idle": False, "phase": "running", "busy": True}

    def make_host(rec, *, version=5):
        now = [0.0]
        holds = []
        changes_calls = []

        class QuietCardHost:
            health = {"antigravity_operations": ["send_only_if_idle", "card", "changes", "select", "state", "receipt"]}

            def _stored(self):
                c = phase_card(rec["phase"], "neon", AGY1)
                c.update(generation=rec["generation"], version=version)
                return {**rec, "card1": c, "version": version, "card_version": version}

            def call(self, method, **params):
                from claude_headless import agy_reads
                assert method == "antigravity"
                op = params["operation"]
                if op == "card":
                    assert params["execution_id"] == AGY1
                    return {"card": self._stored(), "store": "fixture", "version": version,
                            "card_version": version, "writer": {"tick_age_ms": 1}}
                if op == "changes":
                    since = params["since"]
                    hold_ms = params.get("hold_ms", 0)
                    changes_calls.append((since, list(params.get("ids") or ()), hold_ms))
                    if since < version:
                        # Real Reader returns the existing card immediately without holding when since < version.
                        return {"rows": [self._stored()], "store": "fixture", "version": version,
                                "has_more": False, "writer": {"tick_age_ms": 1}}
                    holds.append(hold_ms)
                    now[0] += hold_ms / 1000.0
                    return {"rows": [], "store": "fixture", "version": version,
                            "has_more": False, "writer": {"tick_age_ms": 1}}
                if op == "select":
                    return {"rows": [agy_reads._record_fields(rec)] if params["value"] == AGY1 else [], "has_more": False}
                if op == "state":
                    return {**rec, "version": version, "card_version": version} if params["execution_id"] == AGY1 else None
                if op == "receipt":
                    return None
                raise AssertionError(f"unexpected call {method} {params}")

        return QuietCardHost(), now, holds, changes_calls

    # Case 1: UNKNOWN for N=4 laps from entry, then LIVE against a quiet done card.
    host, now, holds, changes_calls = make_host(idle_rec, version=5)
    n_unknown = 4
    reresolve_calls = 0

    def reresolve_then_live():
        nonlocal reresolve_calls
        reresolve_calls += 1
        assert reresolve_calls <= 20, "spun back-to-back without holding"
        if reresolve_calls <= n_unknown:
            return addr_mod.Resolved(f"program:{PROG}", "program", target=PROG,
                                     status=ResolveStatus.UNKNOWN, reason="workflowy coverage silent")
        return addr_mod.Resolved(f"program:{PROG}", "program", target=PROG,
                                 status=ResolveStatus.LIVE, session=AGY1,
                                 canonical=f"program:{PROG}", program=PROG)

    lines = []
    got = oc_steer.agy_queue(
        host, AGY1, deadline=200.0, out=lines.append, clock=lambda: now[0], reresolve=reresolve_then_live,
    )
    assert got is not None and got[0] == "open" and got[2]["execution_id"] == AGY1
    assert len(holds) == n_unknown
    assert reresolve_calls <= len(holds) + 1
    assert changes_calls and all(since == 5 for since, _ids, _ms in changes_calls)
    assert sum("❓" in line and "workflowy coverage silent" in line for line in lines) == 1

    # Case 2: LIVE -> follow holds -> mid-wait UNKNOWN -> holds on card until deadline, never spinning.
    host2, now2, holds2, changes_calls2 = make_host(busy_rec, version=7)
    reresolve_calls2 = 0

    def live_then_unknown():
        nonlocal reresolve_calls2
        reresolve_calls2 += 1
        assert reresolve_calls2 <= 20, "spun back-to-back without holding"
        if reresolve_calls2 == 1:
            return addr_mod.Resolved(f"program:{PROG}", "program", target=PROG,
                                     status=ResolveStatus.LIVE, session=AGY1,
                                     canonical=f"program:{PROG}", program=PROG)
        return addr_mod.Resolved(f"program:{PROG}", "program", target=PROG,
                                 status=ResolveStatus.UNKNOWN, reason="meta read silent")

    lines2 = []
    got2 = oc_steer.agy_queue(
        host2, AGY1, deadline=75.0, out=lines2.append, clock=lambda: now2[0], reresolve=live_then_unknown,
    )
    assert got2 == ("unknown", "meta read silent", {})
    assert len(holds2) == 3
    assert reresolve_calls2 <= len(holds2) + 1
    assert changes_calls2 and all(since == 7 for since, _ids, _ms in changes_calls2)
    assert sum("❓" in line and "meta read silent" in line for line in lines2) == 1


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


def test_u06_l3_deleted_agy_fallback_and_zero_give_sid_remedies(monkeypatch):
    """U06-L3 cleanup (C7): _agy_without_meta_feed deleted and no resolve_conductor error steers onto --sid."""
    assert not hasattr(oc_steer, "_agy_without_meta_feed")

    async def meta_unavailable(_prog):
        return None, "unavailable (RuntimeError: store locked)"
    monkeypatch.setattr(oc_steer, "_meta_program_now", meta_unavailable)
    with pytest.raises(SystemExit) as e1:
        asyncio.run(oc_steer.resolve_conductor(PROG, None, []))
    assert "Meta unavailable" in str(e1.value.code) and "give --sid" not in str(e1.value.code)

    async def meta_no_rows(_prog):
        return NS(name=PROG, tenures=[], lifecycle={}, coverage={"workflowy": "ok"}), ""
    monkeypatch.setattr(oc_steer, "_meta_program_now", meta_no_rows)
    with pytest.raises(SystemExit) as e2:
        asyncio.run(oc_steer.resolve_conductor(PROG, None, []))
    assert "no `sessions` registry rows" in str(e2.value.code) and "give --sid" not in str(e2.value.code)

    async def meta_not_live(_prog):
        return NS(
            name=PROG,
            conductor=None,
            tenures=[{"number": 2, "session": AGY1, "state": "stopped", "live": False}],
            lifecycle={"sealed": None},
            coverage={"antigravity": "ok", "workflowy": "ok"},
        ), ""
    monkeypatch.setattr(oc_steer, "_meta_program_now", meta_not_live)
    with pytest.raises(SystemExit) as e3:
        asyncio.run(oc_steer.resolve_conductor(PROG, None, []))
    assert "no registry row has a LIVE session" in str(e3.value.code) and "give --sid" not in str(e3.value.code)

    async def meta_missing_oc(_prog):
        return NS(
            name=PROG,
            conductor={"number": 2, "session": "ses_missing", "state": "running"},
            tenures=[{"number": 2, "session": "ses_missing", "state": "running", "live": True}],
            lifecycle={"sealed": None},
            coverage={"opencode": "ok", "workflowy": "ok"},
        ), ""
    monkeypatch.setattr(oc_steer, "_meta_program_now", meta_missing_oc)
    with pytest.raises(SystemExit) as e4:
        asyncio.run(oc_steer.resolve_conductor(PROG, None, [{"id": "ses_other"}]))
    assert "session list does not hold it" in str(e4.value.code) and "give --sid" not in str(e4.value.code)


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
