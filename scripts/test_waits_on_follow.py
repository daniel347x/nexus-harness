"""P3 W1.3 presentation goldens and no timer loops, using fixture cards and stored replies."""
import ast
import inspect
import textwrap
from types import SimpleNamespace

import pytest

import oc_agy
import oc_ask
import oc_backend
import oc_claude
import oc_seat
import oc_steer
import seat_turn as st
from test_seat_turn_card import CC, AGY, OC
from test_turn_end_on_card import phase_card

REAL_FOLLOW = st.follow
REAL_CARD_TURN = st._card_turn
REAL_TURN_END = st.turn_end


@pytest.fixture
def presentation(monkeypatch):
    now, followed = [0.0], []
    selected = {"phase": "done"}
    record = {"execution_id": AGY, "native_session_id": "native", "generation": 1, "socket": "[ap:FIXTUR]",
              "labels": {}, "owner": "owned", "state": "ready", "last_input_uuid": "input",
              "delivery": {"required_incomplete": False, "complete": True}}
    def verdict(sid, **_kw):
        return st.TurnEnd(selected["phase"], reasons=("Fixture reason.",), evidence={
            "record": {**record, "execution_id": sid}, "receipt": {"completed": True, "results": []},
            "result": {"result": "Final reply."}, "messages": [], "recovery": None})
    def follow(sid, *, deadline):
        followed.append((sid, deadline))
        yield phase_card(selected["phase"], "neon" if sid == AGY else "claude" if sid == CC else "opencode", sid)
        now[0] = deadline
    def no_sleep(*_):
        pytest.fail("A wait body slept instead of holding on follow")
    monkeypatch.setattr(st, "follow", follow)
    monkeypatch.setattr(st, "turn_end", verdict)
    monkeypatch.setattr(st, "_card_turn", lambda current, **_kw: verdict(current["id"]))
    monkeypatch.setattr(oc_agy, "state", lambda *_: record)
    monkeypatch.setattr(oc_agy, "collection", lambda *_a, **_kw: (0, "Socket report."))
    monkeypatch.setattr(oc_agy, "wait_summary", lambda *_a, **_kw: ["Native summary."])
    monkeypatch.setattr(oc_agy, "turn_reply", lambda *_a, **_kw: {"completed": True, "text": "Final reply."})
    monkeypatch.setattr(oc_claude, "describe", lambda *_: "fixture")
    monkeypatch.setattr(oc_claude, "_quota", lambda *_: "Quota fixture.")
    monkeypatch.setattr(oc_claude, "fork_cache", lambda *_: None)
    monkeypatch.setattr(oc_claude, "fork_notice_line", lambda *_: None)
    monkeypatch.setattr(oc_claude, "channels_warning_line", lambda *_: None)
    monkeypatch.setattr(oc_claude, "_escalation_lines", lambda *_: [])
    monkeypatch.setattr(oc_claude, "_result_lines", lambda *_: ["Final reply."])
    monkeypatch.setattr(oc_seat, "proxy_retry_state", lambda *_: None)
    monkeypatch.setattr(oc_seat, "split_session_turns", lambda *_: ([], []))
    monkeypatch.setattr(oc_seat, "fork_cache_account", lambda *_: None)
    monkeypatch.setattr(oc_seat, "format_fork_cache", lambda *_a, **_kw: None)
    monkeypatch.setattr(oc_seat, "oc_request", lambda *_: (200, {"id": OC, "metadata": {"kind": "seat"}}))
    monkeypatch.setattr(oc_seat, "time", SimpleNamespace(time=lambda: now[0], monotonic=lambda: now[0],
                                                       sleep=no_sleep))
    monkeypatch.setattr(oc_steer, "time", SimpleNamespace(monotonic=lambda: now[0], sleep=no_sleep,
                                                        strftime=lambda *_: "12:00:00"))
    monkeypatch.setattr(oc_ask, "_agy_call", lambda *_a, **_kw: {"status": "accepted"})
    monkeypatch.setattr(oc_ask, "agy_answer", lambda *_a, **_kw:
                        ("answered", "Final reply.") if selected["phase"] == "done" else
                        ("attention", "Fixture reason.") if selected["phase"] == "attention" else None)
    monkeypatch.setattr(oc_steer, "agy_gate", lambda *_a, **_kw:
                        ("open", "Fixture reason.") if selected["phase"] == "done" else
                        ("refuse", "Fixture reason.") if selected["phase"] == "attention" else
                        ("wait", "Fixture reason."))
    return SimpleNamespace(now=now, followed=followed, selected=selected, host=SimpleNamespace(),
                           clock=lambda: now[0], sleep=no_sleep)


@pytest.mark.parametrize("owner,sid", [("opencode", OC), ("claude", CC), ("neon", AGY), ("neon_turn", AGY)])
@pytest.mark.parametrize("phase,code", [("done", 0), ("attention", 4), ("unknown", 5), ("running", 2)])
def test_wait_golden_outputs_and_codes(presentation, capsys, owner, sid, phase, code):
    p, out = presentation, []
    p.selected["phase"] = phase
    if owner == "opencode":
        actual = oc_seat.do_wait(sid, 10)
        out = capsys.readouterr().out.splitlines()
        prefix = f"{'❓ ' if phase == 'unknown' else '⚙️  ' if phase == 'running' else '   '}{sid}"
        first = f"{prefix} unknown: Fixture reason." if phase == "unknown" else f"{prefix} Fixture reason."
        if phase in ("done", "attention"):
            expected = [first, f"{'✅' if phase == 'done' else '⚠️ '} {sid} idle · seat · 0 turn(s) · $0.0000 · outcome ?"]
        elif phase == "unknown":
            expected = [first, f"❓ {sid} UNKNOWN after 10s: Fixture reason.. Never treat it as done; read its socket for "
                        f"landed work, and call `{oc_seat.SEAT_HINT} wait {sid} --max 10` again."]
        else:
            expected = [first, f"⏳ {sid} still running after 10s (Fixture reason.) — call "
                        f"`{oc_seat.SEAT_HINT} wait {sid} --max 10` again"]
    elif owner == "claude":
        actual = oc_claude.wait(sid, max_s=10, host=p.host, out=out.append, clock=p.clock, sleep=p.sleep)
        if phase == "done":
            expected = [f"✅ {sid} done · fixture · socket [ap:FIXTUR]", "Final reply."]
        elif phase == "attention":
            expected = [f"⚠️  {sid} NEEDS ATTENTION · fixture · socket [ap:FIXTUR]", "   - Fixture reason.", "Final reply."]
        elif phase == "unknown":
            expected = [f"❓ {sid} unknown: Fixture reason.", f"❓ {sid} UNKNOWN after 10s: Fixture reason.. Never treat "
                        f"it as done; read its socket for landed work, and call `{oc_claude.HINT} wait {sid} --max 10` again."]
        else:
            expected = [f"⚙️  {sid} running: Fixture reason.", f"⏳ {sid} still running after 10s — call "
                        f"`{oc_claude.HINT} wait {sid} --max 10` again"]
    else:
        wait = oc_agy.wait if owner == "neon" else oc_agy.wait_turn
        actual = wait(sid, max_s=10, host=p.host, out=out.append, clock=p.clock, sleep=p.sleep)
        if phase == "done":
            expected = [f"✅ {sid} done", "Socket report." if owner == "neon" else "Final reply."]
        elif phase == "attention":
            expected = [f"⚠️ {sid} NEEDS ATTENTION: Fixture reason.",
                        f"   inspect: oc.sh seat info {sid} --diagnostics"]
        else:
            tail = " Native work was not stopped." if owner == "neon" else ""
            route = "wait" if owner == "neon" else "wait --fork"
            line = f"{'❓ UNKNOWN' if phase == 'unknown' else '⏳ Still running'}: {sid} · Fixture reason.; re-arm " \
                   f"`{oc_agy.HINT} {route} {sid} --max 10`.{tail}"
            expected = [line]
    assert actual == code
    assert out == expected
    assert p.followed == [(sid, 10)]


@pytest.mark.parametrize("phase,expected", [
    ("done", ("answered", "Final reply.")), ("attention", ("attention", "Fixture reason.")),
    ("running", ("not yet", "its turn on the question is still running (receipt state: accepted)"))])
def test_ask_wait_golden_reply(presentation, phase, expected):
    p = presentation
    p.selected["phase"] = phase
    assert oc_ask.wait_agy(p.host, AGY, "input", deadline=10, clock=p.clock, sleep=p.sleep) == expected
    assert p.followed == [(AGY, 10)]


@pytest.mark.parametrize("phase", ["done", "running", "attention"])
def test_steer_queue_golden_admission(presentation, phase):
    p, out = presentation, []
    p.selected["phase"] = phase
    call = lambda: oc_steer.agy_queue(p.host, AGY, deadline=10, out=out.append, clock=p.clock, sleep=p.sleep)
    if phase == "attention":
        with pytest.raises(SystemExit, match="REFUSED while waiting"):
            call()
        assert out == []
    elif phase == "done":
        assert call()[:2] == ("open", "Fixture reason.")
        assert out == ["   ▶ 12:00:00 its turn is over after 0s of watching: Fixture reason."]
    else:
        assert call() is None
        assert out == ["   ⏳ 12:00:00 still Fixture reason.; sending the moment it ends"]
    assert p.followed == [(AGY, 10)]


def test_np2_no_sleep_call_in_any_wait_body():
    targets = [oc_seat.do_wait, oc_claude.wait, oc_agy.wait, oc_agy.wait_turn, oc_ask.wait_agy, oc_steer.agy_queue]
    if hasattr(oc_agy, "_resolve_prefix"):
        targets.append(oc_agy._resolve_prefix)
    for function in targets:
        tree = ast.parse(textwrap.dedent(inspect.getsource(function)))
        body = ast.Module(body=tree.body[0].body, type_ignores=[])
        assert not any(isinstance(node, ast.Call) and
                       ((isinstance(node.func, ast.Name) and node.func.id == "sleep") or
                        (isinstance(node.func, ast.Attribute) and node.func.attr == "sleep"))
                       for node in ast.walk(body)), function.__qualname__


@pytest.mark.parametrize("owner", ["claude", "neon", "neon_turn", "opencode"])
def test_handover_is_checked_on_an_empty_held_return(monkeypatch, presentation, capsys, owner):
    p, out, checks = presentation, [], []
    p.selected["phase"] = "running"
    sid = CC if owner == "claude" else OC if owner == "opencode" else AGY
    monkeypatch.setattr(st, "follow", REAL_FOLLOW)
    monkeypatch.setattr(st, "card", lambda *_: phase_card("running", "opencode" if sid == OC else
                                                       "claude" if sid == CC else "neon", sid))
    monkeypatch.setattr(st, "time", SimpleNamespace(monotonic=lambda: p.now[0]))
    def component(name, cursor, ids, hold_s, stop):
        p.now[0] += 1
        return {"cursor": cursor, "cards": [], "reset": False, "writer": {"tick_age_ms": 1}}
    monkeypatch.setattr(st, "_component_changes", component)
    def superseded():
        checks.append(1)
        return "HANDED OVER" if len(checks) == 3 else None
    if owner == "opencode":
        code = oc_seat.do_wait(sid, 10, superseded=superseded)
        out = capsys.readouterr().out.splitlines()
    else:
        wait = oc_claude.wait if owner == "claude" else oc_agy.wait if owner == "neon" else oc_agy.wait_turn
        code = wait(sid, host=p.host, max_s=10, out=out.append, clock=p.clock,
                    sleep=p.sleep, superseded=superseded)
    assert code == 9 and out[-1] == "HANDED OVER" and len(checks) == 3


def test_ask_unknown_receipt_at_deadline_keeps_its_golden_answer(monkeypatch, presentation):
    p = presentation
    p.selected["phase"] = "unknown"
    def gap(*_args, **_kw):
        raise oc_backend.SeatError("Fixture receipt gap", oc_backend.EXIT_UNKNOWN)
    monkeypatch.setattr(oc_ask, "_agy_call", gap)
    assert oc_ask.wait_agy(p.host, AGY, "input", deadline=10, clock=p.clock, sleep=p.sleep) == (
        "unknown", "the question was sent, but its receipt cannot be read now (Fixture receipt gap)")
    assert p.followed == [(AGY, 10)]


def test_steer_unknown_card_at_deadline_keeps_its_golden_answer(monkeypatch, presentation):
    import session_card
    p, out = presentation, []
    p.selected["phase"] = "unknown"

    def follow_read_unavailable(sid, *, deadline):
        p.followed.append((sid, deadline))
        yield session_card.unknown_card(id=sid, runtime="neon", store={"kind": "host_neon"},
                                        codes=["read_unavailable"])
        p.now[0] = deadline

    monkeypatch.setattr(st, "follow", follow_read_unavailable)
    assert oc_steer.agy_queue(p.host, AGY, deadline=10, out=out.append, clock=p.clock, sleep=p.sleep) == (
        "unknown", "Fixture reason.", {})
    assert out == ["   ❓ 12:00:00 UNKNOWN: the Antigravity host does not answer (Fixture reason.); "
                   "the message is still held HERE, watching until --max"]
    assert p.followed == [(AGY, 10)]

    out_behind = []
    p.followed.clear()
    p.now[0] = 0.0

    def follow_behind(sid, *, deadline):
        p.followed.append((sid, deadline))
        yield session_card.unknown_card(id=sid, runtime="neon", store={"kind": "host_neon"},
                                        behind=True, codes=["card_stale"])
        p.now[0] = deadline

    monkeypatch.setattr(st, "follow", follow_behind)
    assert oc_steer.agy_queue(p.host, AGY, deadline=10, out=out_behind.append, clock=p.clock, sleep=p.sleep) == (
        "unknown", "Fixture reason.", {})
    assert out_behind == ["   ❓ 12:00:00 UNKNOWN: card updating, message held (Fixture reason.); "
                          "watching until --max"]
    assert all("does not answer" not in line for line in out_behind)
    assert p.followed == [(AGY, 10)]


def test_steer_writer_stalling_during_an_empty_hold_is_unknown(monkeypatch, presentation):
    p, out = presentation, []
    p.selected["phase"] = "running"
    def follow(sid, *, deadline):
        current = phase_card("running", "neon", sid)
        yield current
        current["writer"] = {"tick_age_ms": 11000, "stalled": True}
        p.now[0] = deadline
    monkeypatch.setattr(st, "follow", follow)
    monkeypatch.setattr(st, "_card_turn", REAL_CARD_TURN)
    got = oc_steer.agy_queue(p.host, AGY, deadline=10, out=out.append, clock=p.clock, sleep=p.sleep)
    assert got is not None and got[0] == "unknown"
    assert any("card updating, message held" in line for line in out)
    assert all("does not answer" not in line for line in out)


@pytest.mark.parametrize("gap", ["Fixture receipt gap", ""])
def test_claude_uncollected_receipt_keeps_done_phase_and_returns_unknown_at_deadline(
        monkeypatch, presentation, gap):
    """The Conductor's collection ruling: a failed read is not a second phase decision."""
    p, out = presentation, []
    p.selected["phase"] = "done"
    monkeypatch.setattr(st, "turn_end", REAL_TURN_END)
    monkeypatch.setattr(st, "_card_turn", REAL_CARD_TURN)
    monkeypatch.setattr(st, "_stored_evidence", lambda *_a, **_kw: {"unavailable": gap})
    monkeypatch.setattr(st, "_watched", lambda *_: 0)
    current = phase_card("done", "claude", CC)
    turn = st.turn_end(CC, host=p.host, record=current)
    assert turn.phase == "done" and turn.live is False and "unavailable" in turn.evidence
    code = oc_claude.wait(CC, max_s=10, host=p.host, out=out.append, clock=p.clock, sleep=p.sleep)
    assert code == oc_backend.EXIT_UNKNOWN and p.now[0] == 10
    assert turn.phase == "done" and current["turn"]["state"] == "idle"
    assert out and "reply was not collected" in out[-1] and "card says done" in out[-1]
    assert not any("✅" in line for line in out)


@pytest.mark.parametrize("owner", ["neon", "neon_turn"])
@pytest.mark.parametrize("error_factory", [
    lambda: OSError("host socket gone"),
    lambda: oc_backend.SeatError("❌ no Antigravity host", oc_backend.EXIT_NO_HOST),
], ids=["oserror", "no_host"])
def test_neon_prefix_resolution_host_gap_returns_unknown_at_deadline(monkeypatch, presentation, owner, error_factory):
    """Step 4: a connection error during prefix resolution never escapes; it holds via changes and exits 5 at deadline."""
    p, out, held = presentation, [], []
    prefix = "agy-22222222"
    def offline(wait=False):
        raise error_factory()
    def changes(cursor, *, ids, hold_s):
        held.append((ids, hold_s))
        p.now[0] = 10.0
        return {"cursor": {}, "cards": [], "reset": {}, "writers": {}}
    monkeypatch.setattr(oc_agy, "connect", offline)
    monkeypatch.setattr(st, "changes", changes)
    wait = oc_agy.wait if owner == "neon" else oc_agy.wait_turn
    code = wait(prefix, max_s=10, host=None, out=out.append, clock=p.clock, sleep=p.sleep)
    assert code == oc_backend.EXIT_UNKNOWN
    assert held == [([prefix], 10.0)]
    assert p.followed == []
    route = "wait" if owner == "neon" else "wait --fork"
    tail = " Native work was not stopped." if owner == "neon" else ""
    assert len(out) == 1 and out[0].startswith(f"❓ UNKNOWN: {prefix} · ")
    assert out[0].endswith(f"; re-arm `{oc_agy.HINT} {route} {prefix} --max 10`.{tail}")


@pytest.mark.parametrize("owner", ["neon", "neon_turn"])
def test_neon_prefix_resolution_recovers_after_transient_host_gap(monkeypatch, presentation, owner):
    """If the host returns before the deadline, prefix resolution holds via changes, resolves, and enters follow."""
    p, out, attempts, held = presentation, [], [0], []
    prefix = "agy-22222222"
    def flaky_connect(wait=False):
        attempts[0] += 1
        if attempts[0] == 1:
            raise OSError("host restarting")
        return p.host
    def changes(cursor, *, ids, hold_s):
        held.append((ids, hold_s))
        p.now[0] += 1.0
        return {"cursor": {}, "cards": [], "reset": {}, "writers": {}}
    monkeypatch.setattr(oc_agy, "connect", flaky_connect)
    monkeypatch.setattr(oc_agy, "resolve_id", lambda handle, host: AGY)
    monkeypatch.setattr(st, "changes", changes)
    wait = oc_agy.wait if owner == "neon" else oc_agy.wait_turn
    code = wait(prefix, max_s=10, host=None, out=out.append, clock=p.clock, sleep=p.sleep)
    assert code == 0 and attempts[0] == 2 and len(held) == 1 and p.followed == [(AGY, 10)]
    assert out[0] == f"✅ {AGY} done"


@pytest.mark.parametrize("owner", ["neon", "neon_turn"])
def test_neon_prefix_resolution_error_and_handover_keep_exit_codes(monkeypatch, presentation, owner):
    """Definite prefix errors return EXIT_ERROR (1); Manager handover during a prefix gap returns EXIT_HANDED_OVER (9)."""
    p, out = presentation, []
    prefix = "agy-22222222"
    def ambiguous(handle, host):
        raise oc_backend.SeatError("❌ agy-22222222 is ambiguous", code="ambiguous_handle")
    monkeypatch.setattr(oc_agy, "resolve_id", ambiguous)
    wait = oc_agy.wait if owner == "neon" else oc_agy.wait_turn
    assert wait(prefix, max_s=10, host=p.host, out=out.append, clock=p.clock, sleep=p.sleep) == oc_backend.EXIT_ERROR
    assert len(out) == 1 and "ambiguous" in out[0]

    out.clear()
    checks = []
    def offline(wait=False):
        raise OSError("host restarting")
    def changes(cursor, *, ids, hold_s):
        p.now[0] += 1.0
        st._check_handover(superseded)
        return {"cursor": {}, "cards": [], "reset": {}, "writers": {}}
    def superseded():
        checks.append(1)
        return "HANDED OVER" if len(checks) >= 2 else None
    monkeypatch.setattr(oc_agy, "connect", offline)
    monkeypatch.setattr(st, "changes", changes)
    assert wait(prefix, max_s=10, host=None, out=out.append, clock=p.clock, sleep=p.sleep, superseded=superseded) == 9
    assert out == ["HANDED OVER"]


@pytest.mark.parametrize("owner", ["neon", "neon_turn"])
def test_neon_prefix_resolution_unmocked_changes_host_gap_returns_unknown(monkeypatch, tmp_path, owner):
    """Unmocked seat_turn.changes path (real _component_changes hold) returns exit 5 without escaping or spinning."""
    monkeypatch.setenv("OC_CLAUDE_HOST_SOCKET", str(tmp_path / "no-host.sock"))
    out = []
    wait = oc_agy.wait if owner == "neon" else oc_agy.wait_turn
    code = wait("agy-22222222", max_s=0.05, host=None, out=out.append)
    assert code == oc_backend.EXIT_UNKNOWN
    assert len(out) == 1 and out[0].startswith("❓ UNKNOWN: agy-22222222 · ")
