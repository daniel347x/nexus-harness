"""The recorded relay wait, over native history reads and live Workflowy notes."""
import json
import sys
from datetime import timedelta

import pytest

import oc_ask
import oc_claude_view
import oc_peek
from fixtures.w1_fixtures import make_card1


ROOT, STEER, DECISION, OLD = "[ap:PROG]", "[ap:STEER]", "[ap:DECISION]", "[ap:OTHER]"
DEADLINE = oc_peek.utc_deadline("2026-11-22T12:50:00Z")
RELAY = "cc-abf00123-baa0-4000-8123-ae0102030405"
OC_SID, OC_MID = "ses_dfcd1e9beffeUXJ4JznwzoYyhr", "msg_2034a4414001hv0WfHfqyhOxpM"
CC_SID, CC_MID = "cc-aabbccdd-abcd-4000-8123-ae0102030405", "baddcafe-abcd-4000-8123-ae0102030405"
REPLY = f"A · GREEN LIGHT {DECISION}, with the recorded conditions.\nNo other launch."


def user(mid):
    return {"id": mid, "type": "user", "text": f"Ask {mid}"}


def said(text, *, finish="stop", parts=()):
    return {"id": "reply", "type": "assistant", "finish": finish,
            "content": [{"type": "text", "text": text}, *parts]}


def decision(text, ap=DECISION):
    return f"[name: not editable] {ap} ⚖️ DECISION · Relay #prog-decision--expand\n{text}"


class World:
    now = 0

    def __init__(self, monkeypatch, claude=False, relay=RELAY, kind="full"):
        self.sid, self.mid = (CC_SID, CC_MID) if claude else (OC_SID, OC_MID)
        self.sent = ("queued, not yet delivered: it lands when the current command finishes "
                     f"(receipt {self.mid}; never resent)" if claude else
                     f"{self.mid} is pending in the session's inbox (taken at its next step boundary)")
        self.notes = {
            STEER: (f"[name: not editable] {STEER} 📨 Steer · for -219\n\n"
                    f"# 📨 Steer · for -219\n\n"
                    f"*Sent by oc_steer.py · steer to the Conductor · session `{self.sid}` · status at send: "
                    f"**busy** · {self.sent}*\n\nDan rules: permission ask.\n" +
                    (f"Relay from: {relay}\n" if relay else "") + f"Another ID quoted in the ask: {CC_MID}.\n"),
            ROOT: f"[name: not editable] {ROOT} Program\n\nThe program root.",
        }
        self.messages = lambda: [user(self.mid)]
        self.hits = ""
        self.reads = []
        self.out = []
        self.laps = []
        self.sleeps = []
        me = self

        class Workflowy:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                pass

            async def read_note_text(self, handle):
                me.reads.append(handle)
                found = me.notes.get(handle, '{"success":false,"error":{"code":"node_not_found"}}')
                return found() if callable(found) else found

            async def call(self, family, verb, params):
                assert (family, verb) == ("node", "search")
                assert (params["root_handle"], params["name_filter"], params["query"]) == (ROOT, "DECISION", RELAY)
                return me.hits

        monkeypatch.setattr(oc_peek, "WorkflowyHTTP", Workflowy)

        def messages(sid):
            assert sid == self.sid
            self.laps.append(self.now)
            return self.messages()

        monkeypatch.setattr(oc_claude_view, "messages", messages)
        monkeypatch.setattr(oc_ask, "oc_recent_messages", lambda sid, **kw: messages(sid)[::-1])
        monkeypatch.setattr(oc_ask, "prompt_evidence", lambda sid, mid: ("pending", None))

        # The program's quick/full kind is Room's alone: `inspect` opens one Room per pass for that typed row only.
        # A fresh in-memory Room over its own store replaces the run's isolated engine store, which holds no index.
        from engine.meta import Meta
        from engine.room import Room
        from fixtures.w1_fixtures import make_meta_store

        def open_room(*_args, **_kwargs):
            store = make_meta_store(programs=[{"handle": ROOT, "core": "PROG", "name": "Program", "kind": kind}])
            return Room.over(store, meta=Meta(store, feeds={}, clock=lambda: 0.0))

        monkeypatch.setattr(Room, "open", open_room)

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds

    def wait(self, seconds=6):
        return oc_peek.wait_steer(ROOT, STEER, DEADLINE, clock=lambda: self.now,
                                  wall=lambda: DEADLINE.timestamp() - seconds, sleep=self.sleep, out=self.out.append)

    @property
    def text(self):
        return "\n".join(self.out)


@pytest.mark.parametrize("claude", [True, False])
def test_first_linked_reply_and_whole_record_return_without_waiting_for_idle(monkeypatch, claude):
    w = World(monkeypatch, claude)
    body = f"A: GREEN LIGHT.\nMaintain the hold on the other work.\nRelay from: {RELAY}\n"
    w.notes[DECISION] = decision(body)
    w.notes[OLD] = decision("Green light for an unrelated request.", OLD)
    # A real accepted input can intervene; the exact relay witness still links this reply to its own record.
    w.messages = lambda: [
        user("old"), said(f"Old reply {DECISION}"), user(w.mid), {"type": "synthetic", "text": f"not a reply {DECISION}"},
        said(f"An unrelated decision is {OLD}."), user("intervening"), said(f"Other answer {OLD}."), said(REPLY),
    ]
    w.hits = f'Source: cache.\nMatched 1 lines in 01234567-0000-0000-0000-000000000000 "{DECISION} ⚖️ DECISION":'
    assert w.wait() == 0
    assert w.laps == [0] and not w.sleeps
    assert w.out == [f"Answer to {STEER} · {w.sid} · {w.mid} (before 2026-11-22T12:50:00Z)",
                     f"Conductor reply:\n{REPLY}\n\nDECISION · {DECISION}\n{body.rstrip()}"]


def test_open_code_queued_then_chat_then_live_record(monkeypatch):
    w = World(monkeypatch)
    w.messages = lambda: [user("previous"), said(f"A stale green light {OLD}")] + (
        [user(w.mid), said(REPLY)] if w.now >= 2 else [])
    w.notes[DECISION] = lambda: decision(f"GREEN LIGHT with conditions. {STEER}") if w.now >= 4 else (
        '{"success":false,"error":{"code":"node_not_found"}}')
    assert w.wait() == 0
    assert w.laps == [0, 2, 4] and w.sleeps == [2, 2]
    assert REPLY in w.text and "stale" not in w.text


def test_legacy_relay_uses_its_own_decision_capture_but_not_an_old_cited_decision(monkeypatch):
    w = World(monkeypatch, relay=None)
    ack = {"success": True, "detail": {"ap_id": DECISION}}
    capture = {"type": "tool", "name": "workflowy_anchor", "state": {"status": "completed",
               "input": {"verb": "point.capture", "params": {"name": "⚖️ DECISION · Relay"}},
               "content": [{"type": "text", "text": json.dumps(ack)}]}}
    w.notes.update({OLD: decision("An old record.", OLD), DECISION: decision("The new record.")})
    w.messages = lambda: [user(w.mid), said(f"Prior example: {OLD}.")] + (
        [said("", parts=[capture]), said(REPLY)] if w.now >= 2 else [])
    assert w.wait() == 0 and w.laps == [0, 2]
    assert "The new record." in w.text and "old record" not in w.text


def test_quick_state_record_from_the_live_root_is_whole_and_must_name_this_relay(monkeypatch):
    w = World(monkeypatch, claude=True, kind="quick")
    def root_note():
        who = RELAY if w.now else "ses_other_fork"
        return (f"{ROOT} Quick\n```yaml\npolicy:\n  profile: quick\nquick_state:\n  record: |-\n"
                f"    Absorbed as a second leg.\n    Relay from: {who}\n```")
    w.notes[ROOT] = root_note
    w.messages = lambda: [user(w.mid), said(f"Absorbed; written in {ROOT} quick_state.record.", finish=None)]
    assert w.wait() == 0 and w.laps == [0, 2]
    assert f"quick_state.record · {ROOT}\nAbsorbed as a second leg.\nRelay from: {RELAY}" in w.text
    assert "ses_other_fork" not in w.text


def test_a_promoted_roots_leftover_quick_state_is_never_its_disposition(monkeypatch):
    """Quick or full is the one test (spec VXED27 §5: oc_common.quick_policy, the root's policy.profile, behind Meta's
    kind), never the mere presence of a quick_state block: a program promoted to full that still carries its old
    quick_state.record naming this relay answers through its DECISION, never that leftover record."""
    w = World(monkeypatch, claude=True)
    w.notes[ROOT] = (f"{ROOT} Promoted\n```yaml\npolicy:\n  profile: full\nquick_state:\n  record: |-\n"
                     f"    Absorbed as a second leg.\n    Relay from: {RELAY}\n```")
    w.messages = lambda: [user(w.mid), said(f"Absorbed; written in {ROOT} quick_state.record.", finish=None)]
    assert w.wait(5) == 2 and "quick_state.record ·" not in w.text


def test_cutoff_keeps_timely_record_evidence_even_if_chat_has_not_arrived(monkeypatch):
    w = World(monkeypatch)
    w.hits = f'Source: cache.\nMatched 1 lines in 01234567-0000-0000-0000-000000000000 "{DECISION} ⚖️ DECISION":'
    w.notes[DECISION] = decision(f"Accepted before the deadline. Relay from: {RELAY}")
    assert w.wait(5) == 2 and w.sleeps == [2, 2, 1]
    assert w.out[0] == f"No complete answer observed for {STEER} by 2026-11-22T12:50:00Z."
    assert "Delivery: delivered" in w.text
    assert f"Live disposition read before cutoff:\nDECISION · {DECISION}\nAccepted" in w.text
    assert "Conductor reply:" not in w.text


def test_queued_at_cutoff_does_not_read_unrelated_history_or_records(monkeypatch):
    w = World(monkeypatch)
    w.messages = lambda: [user("other"), said(REPLY)]
    assert w.wait(3) == 2 and w.laps == [0, 2] and w.sleeps == [2, 1]
    assert w.reads == [STEER] and w.sent in w.text
    assert REPLY not in w.text and "No complete answer observed" in w.text


def test_reply_without_its_record_is_partial_and_a_cutoff_race_is_not_a_green_light(monkeypatch):
    w = World(monkeypatch)
    w.messages = lambda: [user(w.mid), said(REPLY)]
    def note_that_arrives_too_late():
        if w.now >= 2:
            w.now = 4  # the read started before the cutoff, but no pair was observed then
            return decision(f"Late green light {STEER}")
        return '{"success":false,"error":{"code":"node_not_found"}}'
    w.notes[DECISION] = note_that_arrives_too_late
    assert w.wait(3) == 2
    assert "Reply evidence (not a complete answer):" in w.text and REPLY in w.text
    assert "Late green light" not in w.text


def test_wait_steer_main_routes_to_read_only_wait_with_the_absolute_deadline(monkeypatch):
    calls = []
    monkeypatch.setattr(oc_peek, "wait_steer", lambda *args: calls.append(args) or 2)
    monkeypatch.setattr(sys, "argv", ["oc_peek", ROOT, "--wait-steer", STEER, "--deadline", "2026-11-22 12:50 UTC"])
    with pytest.raises(SystemExit) as error:
        oc_peek.main()
    assert error.value.code == 2
    assert calls == [(ROOT, STEER, DEADLINE)] and DEADLINE.utcoffset() == timedelta(0)
    with pytest.raises(oc_peek.argparse.ArgumentTypeError):
        oc_peek.utc_deadline("2026-11-22T12:50:00")


# ------------------------------------------------------------------------------------ peek --program (spec VXED27 §5 C6)

def test_peek_by_program_reads_the_conductor_meta_names(monkeypatch):
    """The Conductor peek reads is Meta's (the real Meta on in-memory adapters, read on a thread), never a rule of its
    own: the newest live row; with nobody live, the newest registry row whose session History holds; and UNKNOWN past
    a newer row whose backend cannot be read: refused, never the older row."""
    import argparse
    import asyncio
    import oc_meta
    from test_engine_meta import card, meta_over
    p, oc1, cc2 = "[ap:PROG01]", "ses_one000000000000000001", "cc-22222222-0000-0000-0000-000000000002"
    registry = [{"number": 1, "execution": {"backend": "opencode", "id": oc1}},
                {"number": 2, "execution": {"backend": "claude", "id": cc2}}]
    roots = {p: {"name": f"{p} 🧰 PROGRAM: Demo", "note": "", "registry": registry}}
    old = {"id": oc1, "title": f"{p}-001 · Demo", "metadata": {"program": p}}
    args = argparse.Namespace(sid=None, program=p, worker=None)
    monkeypatch.setattr(oc_peek, "archived_sessions", lambda live_ids, **_: [])

    def peek(sessions, **world):
        monkeypatch.setattr(oc_meta, "open_meta", lambda **_: meta_over(roots=roots, **world))
        return asyncio.run(oc_peek.select_sessions(args, sessions, {}))
    # -002 runs on Claude: named, though this run's OpenCode list holds only the older -001
    assert peek([old], opencode=[old], claude=[card(cc2, program=p)]) == [{"id": cc2}]
    # nobody live (-002 gone from the host, -001 gone from the server): the newest row History holds
    kept = {"id": cc2, "title": f"{p}-002 · Demo"}
    monkeypatch.setattr(oc_peek, "archived_sessions", lambda live_ids, **_: [kept])
    assert peek([]) == [kept]
    # a newer OpenCode row (-003) while OpenCode is silent: UNKNOWN, refused
    roots[p]["registry"] = [*registry, {"number": 3, "execution": {"backend": "opencode", "id": "ses_three"}}]
    with pytest.raises(SystemExit) as refused:
        peek([], claude=[card(cc2, program=p)], silent=("opencode",))
    assert "UNKNOWN: row -003 (ses_three)" in str(refused.value.code) and "use --sid" in str(refused.value.code)


# ------------------------------------------------------------------------------------ peek --index concise output

def test_render_index_caps_to_newest_with_shared_cap_line_and_shortens_tools(capsys):
    msgs = []
    for i in range(50):
        msgs.append({
            "id": f"m{i}",
            "type": "assistant",
            "agent": "quick-sol61-xhigh",
            "time": {"created": 1_700_000_000_000 + i * 1000, "completed": 1_700_000_001_500 + i * 1000},
            "content": [
                {"type": "reasoning", "text": f"thinking {i}"},
                {"type": "tool", "name": "mcp__workflowy__node", "state": {"status": "completed"}},
                {"type": "tool", "name": "mcp__workflowy__node", "state": {"status": "completed"}},
                {"type": "tool", "name": "workflowy_anchor", "state": {"status": "completed"}},
                {"type": "tool", "name": "mcp__context__context_status", "state": {"status": "completed"}},
                {"type": "tool", "name": "Bash", "state": {"status": "completed"}},
                {"type": "text", "text": f"message body {i}"},
            ],
        })
    oc_peek.render_index(msgs, limit=40, agent="quick-sol61-xhigh")
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert lines[0] == "+10 more earlier · --all"
    assert len(lines) == 41
    assert lines[1].startswith("#10 ") and lines[-1].startswith("#49 ")
    assert "#9 " not in out
    assert "[thinking, text, wf.node×2, wf.anchor, context_status, Bash]" in lines[1]
    assert "mcp__workflowy__" not in out and "tool:" not in out
    assert "(quick-sol61-xhigh)" not in out

    # Exact boundary: 40 messages emit no cap line; --all (limit=None) shows every message from #0.
    oc_peek.render_index(msgs[:40], limit=40, agent="quick-sol61-xhigh")
    exact = capsys.readouterr().out
    assert "+0" not in exact and "--all" not in exact and len(exact.splitlines()) == 40
    oc_peek.render_index(msgs, limit=None, agent="quick-sol61-xhigh")
    full = capsys.readouterr().out
    assert "--all" not in full and full.splitlines()[0].startswith("#0 ") and len(full.splitlines()) == 50


def room_row(sid, title=None, phase="done", agent=None, model=None, **card):
    """One in-memory Room session row: a constructor-valid card/1 plus the typed facts Room projects."""
    from engine.meta import rules
    facts = {"card1": make_card1(sid, phase=phase, **card)}
    if agent:
        facts["agent"] = agent
    if model:
        facts["model"] = model
    return {"id": sid, "backend": rules.backend_of(sid), "title": title or sid, "facts": facts}


def room_factory(*rows):
    """A fresh Room over an in-memory store for each open; each `rows` entry is a zero-argument row builder."""
    from engine.room import Room
    from fixtures.w1_fixtures import make_meta_store

    def open_room():
        return Room.over(make_meta_store(sessions=[make() for make in rows]))
    return open_room


def test_peek_index_cli_defaults_to_40_and_all_shows_every_message(monkeypatch, capsys):
    import asyncio
    msgs = [{"id": f"m{i}", "type": "user", "time": {"created": 1_700_000_000_000 + i * 1000}, "text": f"turn {i}"}
            for i in range(45)]
    monkeypatch.setattr(oc_peek, "_open_room", room_factory(lambda: room_row(OC_SID, "demo", phase="running", agent="build")))
    monkeypatch.setattr(oc_peek, "conversation", lambda sid, original=False: {
        "messages": msgs, "copy": "live", "label": "live", "row": None})

    with pytest.raises(SystemExit) as ok:
        oc_peek.main(["--sid", OC_SID, "--index"])
    assert ok.value.code == 0
    out = capsys.readouterr().out
    assert "+5 more earlier · --all" in out and "#5 " in out and "#44 " in out and "#4 " not in out
    assert "=" * 20 not in out

    with pytest.raises(SystemExit) as ok_all:
        oc_peek.main(["--sid", OC_SID, "--index", "--all"])
    assert ok_all.value.code == 0
    out_all = capsys.readouterr().out
    assert "--all" not in out_all and "#0 " in out_all and "#44 " in out_all


def test_peek_agy_sid_skips_opencode_claude_hydrates_lazily_and_supports_wait_steer(monkeypatch, capsys):
    """U06-L5 Surface 1: --sid agy-… / antigravity:agy-… skips OpenCode & Claude walks, calls zero tool_step on
    --index, hydrates tool_step on --grep and --at (tools=io), and parses/follows agy- steers in --wait-steer."""
    import oc_agy
    from oc_backend import SeatError

    AGY_SID = "agy-9369d651-1111-4111-8111-111111111111"
    tool_step_calls = []
    rows = [
        {"seq": 0, "uuid": "u0", "time": "2026-12-08T01:00:00Z", "generation": 1, "native_session_id": "n1",
         "step_index": 0, "native_type": "USER_INPUT", "native_source": "USER_EXPLICIT", "native_status": "DONE",
         "text": "Run check", "calls": []},
        {"seq": 1, "uuid": "u1", "time": "2026-12-08T01:00:05Z", "generation": 1, "native_session_id": "n1",
         "step_index": 1, "native_type": "GENERIC", "native_source": "MODEL", "native_status": "DONE",
         "text": "", "calls": [{"block": 0, "id": "agy-step-1", "name": "mcp_workflowy_node", "nativeCallId": "c1",
                                "inputBytes": 20, "previewData": {"verb": "read"}, "status": "stored",
                                "outputBytes": 50, "outputSource": "committed-step"}]},
        {"seq": 2, "uuid": "u2", "time": "2026-12-08T01:00:10Z", "generation": 1, "native_session_id": "n1",
         "step_index": 2, "native_type": "PLANNER_RESPONSE", "native_source": "MODEL", "native_status": "DONE",
         "text": "All clear.", "model": "gemini-4-neon", "calls": []},
    ]
    card = {"execution_id": AGY_SID, "id": AGY_SID, "agent": "quick-neon-xhigh", "model": "gemini-4-neon",
            "labels": {"title": "Neon Peek Target"}, "created": 1796700000, "recency": 1796700010,
            "owner": "gone", "phase": "done"}

    class FakeAgyHost:
        health = {"antigravity_interface": 1, "antigravity_events": 1,
                  "antigravity_operations": ["select", "resolve", "events", "tool_step", "receipt"]}
        def call(self, method, **p):
            op = p["operation"]
            if op == "resolve":
                return {"execution_id": AGY_SID}
            if op == "select":
                return {"rows": [card], "has_more": False}
            if op == "events":
                return {"execution_id": AGY_SID, "epoch": "ep1", "store": "s", "generation": 1,
                        "offset": 0, "total": len(rows), "has_more": False, "next_offset": None, "rows": rows}
            if op == "tool_step":
                tool_step_calls.append(p["step_index"])
                return {"call": rows[1]["calls"][0], "bodyLimit": False,
                        "input": '{"verb":"read","params":{"node_handle":"[ap:ABCDEF]"}}',
                        "output": "HYDRATED_NEEDLE_XYZ", "outputFailure": None}
            if op == "receipt":
                return {"consumed": True, "generation": 1, "consumption_step": 0}
            raise AssertionError(op)

    monkeypatch.setattr(oc_peek, "oc_sessions", lambda: pytest.fail("agy- peek must skip oc_sessions"))
    monkeypatch.setattr(oc_peek, "oc_status", lambda: pytest.fail("agy- peek must skip oc_status"))
    monkeypatch.setattr(oc_peek, "claude_inventory", lambda **kw: pytest.fail("agy- peek must skip claude_inventory"))
    monkeypatch.setattr(oc_peek, "_open_room", room_factory(lambda: room_row(AGY_SID, "Neon Peek Target")))
    monkeypatch.setattr(oc_agy, "connect", lambda **kw: FakeAgyHost())

    # --index with antigravity: prefix -> zero tool_step RPCs
    with pytest.raises(SystemExit) as ok:
        oc_peek.main(["--sid", "antigravity:" + AGY_SID[:12], "--index"])
    assert ok.value.code == 0 and tool_step_calls == []
    out = capsys.readouterr().out
    assert "Neon Peek Target" in out and "wf.node" in out and "All clear." in out

    # --grep hydrates tool_step and finds hydrated output
    with pytest.raises(SystemExit) as ok_g:
        oc_peek.main(["--sid", AGY_SID, "--grep", "HYDRATED_NEEDLE_XYZ"])
    assert ok_g.value.code == 0 and tool_step_calls == [1]
    assert "HYDRATED_NEEDLE_XYZ" in capsys.readouterr().out

    # --at 1 (default tools=io) hydrates tool_step
    tool_step_calls.clear()
    with pytest.raises(SystemExit) as ok_a:
        oc_peek.main(["--sid", AGY_SID, "--at", "1", "--before", "0", "--after", "0"])
    assert ok_a.value.code == 0 and tool_step_calls == [1]
    assert "HYDRATED_NEEDLE_XYZ" in capsys.readouterr().out

    # --wait-steer header & _after_steer accept agy-
    steer_note = (
        "# Steer\n\n"
        f"*Sent by oc_steer.py · steer to the Conductor · session `{AGY_SID}` · "
        "status at send: **idle** · accepted 11111111-1111-4111-8111-111111111111*\n\n"
        f"Relay from: {AGY_SID}\nPlease check."
    )
    sid, mid, _deliv, relay = oc_peek._steer_input(steer_note)
    assert sid == AGY_SID and mid == "11111111-1111-4111-8111-111111111111" and relay == AGY_SID
    after = oc_peek._after_steer(AGY_SID, mid)
    assert after is not None and [m["id"] for m in after] == ["u1", "u2"]

    # Host offline and no History copy -> the block names the unreadable copy (exit 1), never an empty answer
    monkeypatch.setattr(oc_agy, "connect", lambda **kw: (_ for _ in ()).throw(SeatError("host offline")))
    monkeypatch.setattr(oc_peek, "archived_sessions", lambda *a, **kw: [])
    with pytest.raises(SystemExit) as err:
        oc_peek.main(["--sid", AGY_SID, "--index"])
    assert err.value.code == 1
    offline = capsys.readouterr().out
    assert "copy: none readable" in offline and "not live" in offline


# -------------------------------------------------------------------- peek --at / --turns / --grep guard (WIOHDG W3)

def test_guard_part_leaves_normal_text_and_guards_huge_multiline_and_single_line():
    normal = "\n".join(f"line {i}" for i in range(20))
    assert oc_peek.guard_part(normal) == normal

    many_lines = "\n".join(f"row-{i:03d}: payload text" for i in range(120))
    guarded = oc_peek.guard_part(many_lines)
    assert "row-000: payload text" in guarded
    assert "row-119: payload text" in guarded
    assert "row-060: payload text" not in guarded
    assert "more lines" in guarded and "· --all]" in guarded

    giant_line = "HEAD_MARKER_" + ("x" * 10_000) + "_TAIL_MARKER"
    guarded_one = oc_peek.guard_part(giant_line)
    assert guarded_one.startswith("HEAD_MARKER_")
    assert guarded_one.endswith("_TAIL_MARKER")
    assert "more chars · --all]" in guarded_one
    assert len(guarded_one) < 2300


def test_peek_window_guards_huge_part_by_default_and_all_or_full_prints_whole(monkeypatch, capsys):
    huge_out = "\n".join(f"out-{i:03d} " + ("z" * 40) for i in range(150))
    msgs = [
        {"id": "m0", "type": "user", "time": {"created": 1_700_000_000_000}, "text": "check huge output"},
        {"id": "m1", "type": "assistant", "agent": "build", "time": {"created": 1_700_000_001_000},
         "content": [
             {"type": "tool", "name": "mcp__workflowy__node",
              "state": {"status": "completed", "input": {"verb": "read"},
                        "content": [{"type": "text", "text": huge_out}]}},
             {"type": "text", "text": "Short answer."},
         ]},
    ]
    monkeypatch.setattr(oc_peek, "_open_room", room_factory(lambda: room_row(OC_SID, "demo", phase="running", agent="build")))
    monkeypatch.setattr(oc_peek, "conversation", lambda sid, original=False: {
        "messages": msgs, "copy": "live", "label": "live", "row": None})

    with pytest.raises(SystemExit) as ok:
        oc_peek.main(["--sid", OC_SID, "--at", "1", "--before", "0", "--after", "0"])
    assert ok.value.code == 0
    out = capsys.readouterr().out
    assert "out-000" in out and "out-149" in out and "out-075" not in out
    assert "more lines" in out and "· --all]" in out
    assert "▸ tool wf.node [completed]" in out and "mcp__workflowy__" not in out
    assert "-" * 20 not in out
    assert "Short answer." in out

    # --all unguards window parts (alias for --full)
    with pytest.raises(SystemExit) as ok_all:
        oc_peek.main(["--sid", OC_SID, "--at", "1", "--before", "0", "--after", "0", "--all"])
    assert ok_all.value.code == 0
    out_all = capsys.readouterr().out
    assert "out-075" in out_all and "· --all]" not in out_all

    # explicit --crop N still uses head char crop (for callers like stallwatch --crop 80)
    with pytest.raises(SystemExit) as ok_crop:
        oc_peek.main(["--sid", OC_SID, "--at", "1", "--before", "0", "--after", "0", "--crop", "80"])
    assert ok_crop.value.code == 0
    out_crop = capsys.readouterr().out
    assert "out-000" in out_crop and "out-149" not in out_crop and "chars; --all to uncrop]" in out_crop


def test_peek_grep_caps_hits_with_shared_cap_line_and_shortens_tools(monkeypatch, capsys):
    msgs = [
        {"id": f"m{i}", "type": "assistant", "agent": "build", "time": {"created": 1_700_000_000_000 + i * 1000},
         "content": [{"type": "tool", "name": "mcp__workflowy__node",
                      "state": {"status": "completed",
                                "content": [{"type": "text", "text": f"needle hit number {i}"}]}}]}
        for i in range(55)
    ]
    monkeypatch.setattr(oc_peek, "_open_room", room_factory(lambda: room_row(OC_SID, "demo", phase="running", agent="build")))
    monkeypatch.setattr(oc_peek, "conversation", lambda sid, original=False: {
        "messages": msgs, "copy": "live", "label": "live", "row": None})

    with pytest.raises(SystemExit) as ok:
        oc_peek.main(["--sid", OC_SID, "--grep", "needle"])
    assert ok.value.code == 0
    out = capsys.readouterr().out
    assert "+15 more hits · --all" in out
    assert "55 hit(s) in 55 messages" in out
    assert "[assistant/wf.node/out]" in out
    assert "mcp__workflowy__" not in out and "-" * 20 not in out

    with pytest.raises(SystemExit) as ok_all:
        oc_peek.main(["--sid", OC_SID, "--grep", "needle", "--all"])
    assert ok_all.value.code == 0
    out_all = capsys.readouterr().out
    assert "+15 more hits" not in out_all and "#54" in out_all


