"""Steering, sealing and preflighting a program whose Conductor or workers run on Claude Code (overnight build U2b),
offline. A Claude-conducted program is built with U2a's own `launch()` against a fake Workflowy root and a scripted fake
Claude host; OpenCode is patched. Covers: the steer gate read off a host record (idle or waiting in background → sent
now; mid-turn → steered at once through the host steer, queued then delivered, or --queue after its turn; a collected
process → resumed first; a scheduled recovery superseded; a Manager, unknown ownership or an escalation → refused; a
host that predates the steer → between turns only), busy Claude workers steered mid-turn, the seal's union across both
backends, and the preflight's Claude host / quota / level checks. Nothing reaches a live service."""
import asyncio
import functools
import io
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import oc_backend
import oc_binding
import oc_claude
import oc_common
import oc_managers
import oc_meta
import oc_preflight
import oc_seal
import oc_steer
from test_oc_claude import FakeHost, eid_of, live
from test_oc_launch_claude import PROG, env, env_meta, launch, rows_of, u04_card  # noqa: F401  (env: the shared fixture, with the real Meta)

STEER_TEXT = "Hold the second wave until the audit lands."
UNKNOWN = {"conversation": None, "backend": None, "manager": None, "numbers": [], "kind": "unknown"}


@pytest.fixture
def steer_env(env, tmp_path, monkeypatch):
    """U2a's Claude-program fixture plus what oc_steer reads: the root through oc_steer's Workflowy, OpenCode's session
    list, an unchecked stamp, instant host polls, and a captured --record."""
    monkeypatch.setattr(oc_steer, "Workflowy", lambda: env.wf)
    monkeypatch.setattr(oc_steer, "WorkflowyHTTP", lambda: env.wf)   # the record home's cache read: never the daemon
    monkeypatch.setattr(oc_steer, "oc_sessions", lambda: env.sessions)
    monkeypatch.setattr(oc_steer, "verify_manager_session", _verified)
    monkeypatch.setattr(oc_steer, "identify", lambda: dict(UNKNOWN))   # never this test run's own session
    monkeypatch.setattr(oc_steer, "CLAUDE_POLL", 0.0)
    monkeypatch.setattr(oc_claude, "deliver", functools.partial(oc_claude.deliver, sleep=lambda s: None))
    monkeypatch.setattr(oc_claude, "steer", functools.partial(oc_claude.steer, sleep=lambda s: None))
    monkeypatch.setattr(oc_claude, "wait_ready", functools.partial(oc_claude.wait_ready, sleep=lambda s: None))
    env.recorded = []
    env.resumed = []
    monkeypatch.setattr(oc_steer, 'resume_card', lambda root, **kw: env.resumed.append((root, kw)))

    async def record(*a, **k):
        env.recorded.append((a, k))
        return '{"success": true, "ap_id": "STEER1"}'
    monkeypatch.setattr(oc_steer, "record_steer", record)
    env.steer_file = tmp_path / "steer.md"
    env.steer_file.write_text(STEER_TEXT, encoding="utf-8")
    return env


async def _verified(nnn, source, **k):
    return "ok", nnn


def steer(env, **kw) -> tuple[int, str]:
    base = dict(program=PROG, file=str(env.steer_file), rules=True, asks=False, sid=None, session="183",
                remember=False, record=False, socket=None, force=False, no_reminder=False, queue=False, max=3000.0,
                dry_run=False, deliver_wait=120.0)
    base.update(kw)
    out = io.StringIO()
    with redirect_stdout(out):
        code = asyncio.run(oc_steer.run(SimpleNamespace(**base)))
    return code, out.getvalue()


def conductor(env) -> tuple[str, dict]:
    """Seat a Claude Conductor through U2a's launch and leave it idle after its ignition turn."""
    assert launch()[0] == 0
    eid = oc_binding.row_session_id(rows_of(env.wf.note)[2])
    rec = env.host.records[eid]
    rec.update(state="ready", setting_control_pending=False, pending_message_uuids=[], native_session_state="idle",
               primary_turn_open=False, native_state_required=True)
    env.host.sent.clear()
    return eid, rec


MESSAGE = f"Dan rules: {STEER_TEXT} (relayed by Manager-Session-183)"


# ------------------------------------------------------------------------------------ the gate (pure)

def test_the_gate_mirrors_the_hosts_send_gate():
    g = oc_steer.claude_gate
    base = live(1, role="conductor", primary_turn_open=False, last_input_uuid="m1")
    assert g(base)[0] == "open" and "idle" in g(base)[1]
    waiting = {**base, "native_session_state": "running", "background_tasks": {"t": {}}}   # own turn closed
    verdict, why = g(waiting)
    assert verdict == "open" and "waiting in the background on 1 task" in why
    assert g({**base, "native_session_state": "running", "primary_turn_open": True})[0] == "steer"
    assert g({**base, "native_session_state": "requires_action", "primary_turn_open": None})[0] == "steer"
    assert g({**base, "native_session_state": None})[0] == "steer"                           # state not known yet
    assert g({**base, "pending_message_uuids": ["m2"]}) == ("steer", "mid-turn: answering an accepted message")
    verdict, why = g({**base, "pending_message_uuids": ["m2"]}, steers=False)                # a host before the steer
    assert verdict == "wait" and "predates mid-turn steering" in why
    retried = {**base, "pending_message_uuids": ["m2"], "native_retry_active": True}    # a retry never blocks a steer
    assert g(retried)[0] == "steer"
    assert g({**base, "native_session_state": "running", "primary_turn_open": True, "native_retry_active": True})[0] == "steer"
    assert g(retried, steers=False)[0] == "wait"
    assert g({**retried, "pending_recovery": "rec-1"}, {"recovery_id": "rec-1", "status": "claimed"})[0] == "wait"
    assert g({**base, "pending_message_uuids": ["m2"], "setting_control_pending": True})[0] == "wait"
    assert g({**base, "state": "initializing"})[0] == "wait"
    assert g({**base, "state": "input_closing"})[0] == "wait"
    assert g({**base, "owner": "draining"})[0] == "wait"
    assert g({**base, "native_retry_active": True})[0] == "wait"
    scheduled = {**base, "pending_recovery": "rec-1"}
    verdict, why = g(scheduled, {"recovery_id": "rec-1", "status": "scheduled"})
    assert verdict == "open" and "supersedes" in why
    assert g(scheduled, {"recovery_id": "rec-1", "status": "claimed"})[0] == "wait"
    gone = {**base, "owner": "gone", "state": "exited"}
    assert g(gone)[0] == "resume"
    assert g({**gone, "pending_recovery": "rec-2"})[0] == "wait"                              # the host resumes it
    assert g({**gone, "last_input_uuid": None})[0] == "refuse"                                # never started
    assert g({**base, "role": "Manager"})[0] == "refuse"
    assert g({**base, "owner": "unknown"})[0] == "refuse"
    # An open escalation never refuses (finding #8): the sender is its addressee, the host records it on the receipt.
    verdict, why = g({**base, "pending_escalations": ["inc-1"]})
    assert verdict == "open" and "1 open escalation(s) go on this message's receipt, not a block" in why
    assert g({**base, "pending_escalations": ["inc-1"], "native_session_state": "running",
              "primary_turn_open": True})[0] == "steer"
    # ... except on a host started before that change, which still refuses (until the guarded restart)
    verdict, why = g({**base, "pending_escalations": ["inc-1"]}, records_escalations=False)
    assert verdict == "refuse" and "seat resolve" in why and "guarded host restart" in why
    assert g({**base, "state": "launch_failed"})[0] == "refuse"


# ------------------------------------------------------------------------------------ steering a Claude Conductor


def u03_a2_paused_program(steer_env, monkeypatch, rec):
    """A halted program Dan paused a minute ago, after its Conductor started (so its start is no work after the pause):
    the real resume_card into this env's Library card, the real allocator lifecycle on a scratch queue page holding it
    for release on resume, and Program Core (the real Meta over this env) reading that same card's stamp. Returns
    (page, cards); Program Core reads the program paused."""
    import time
    from test_engine_meta import pause_block
    from test_oc_launch_claude import env_meta
    now = time.time()
    rec.update(first_launched_at=now - 120)
    page = u04_real_stamps(monkeypatch, held_at=now - 3600)
    cards = u04_card("halted")

    def program_core(**_):
        meta = env_meta(steer_env)
        meta.feeds["records"].card = lambda handle: cards.load(PROG, strict=True)
        return meta
    monkeypatch.setattr(oc_meta, "open_meta", program_core)
    steer_env.wf.note += pause_block(at=now - 60)
    assert oc_meta.open_meta().program(PROG).status == "paused"
    return page, cards


# ------------------------------------------------------------------------------------ U04: how a steer's stamp came

def u04_real_stamps(monkeypatch, *, held_at):
    """After the Conductor's launch (whose own queue event is not the steer's): the real resume_card, into this env's
    own Library (never the env's capturing double), and the real allocator queue lifecycle on a scratch queue page whose
    PROG01 entry is held at `held_at` for release on resume; returns the page."""
    import oc_allocator_queue
    import oc_card
    import oc_posture as posture
    from test_oc_allocator_queue import Page
    page = Page('```yaml\nallocator_queue:\n  - program: "[ap:PROG01]"\n    words: Scratch program\n'
                '    hold: Scratch hold\n    release: resume\n'
                f'    held_at: "{posture.iso(held_at)}"\n```\n')
    async def event(program, args=None, **kw):
        await oc_allocator_queue.lifecycle(page, program, args, page="[ap:SCRTCH]", **kw)
    monkeypatch.setattr(oc_allocator_queue, "event", event)
    monkeypatch.setattr(oc_steer, "resume_card", oc_card.resume_card)
    return page


OPEN_OPENCODE_ROW = ('    - number: 3\n      opencode_session_id: "ses_new3"\n      entry_action: resume\n'
                     '      human_present: false\n      authority: "[ap:AUTH01]"\n      state: running\n'
                     '      report: null\n      briefs: []\n')


def newer_open_opencode_row(env):
    """An open OpenCode row (-003) newer than the Claude Conductor (-002): R9 reads an open row only (a closed one is
    history, whatever its backend)."""
    env.wf.note = env.wf.note.replace("  sessions:\n", "  sessions:\n" + OPEN_OPENCODE_ROW, 1)


# ------------------------------------------------------------------------------------ steering a Claude worker

def worker(env, n=7, **kw) -> str:
    fields = dict(role="worker", program=PROG, socket="[ap:SOCK01]", primary_turn_open=False, last_input_uuid="m1",
                  owning_conductor=eid_of(99), labels={"kind": "seat", "quick": True, "title": f"{PROG} ⚡ worker"})
    rec = live(n, **{**fields, **kw})
    env.host.records[rec["execution_id"]] = rec
    return rec["execution_id"]


# ------------------------------------------------------------------------------------ steering a Manager conversation

def managers(env, monkeypatch, *, current="260", older="259") -> dict[str, str]:
    """Fake Manager conversations and directory: current and older primaries, another older primary, open and closed
    sub-sessions → {number: execution id}. Defaults are current 260 and older 259."""
    import oc_managers
    ids, convs = {}, {}
    for n, num in ((21, current), (22, "260-a"), (23, "258-b"), (24, older), (25, "258"), (26, "259-a")):
        rec = live(n, role="Manager", primary_turn_open=False, last_input_uuid="m1", socket=None,
                   labels={"title": f"Manager-Session-{num}"})
        env.host.records[rec["execution_id"]] = rec
        ids[num] = rec["execution_id"]
        convs[rec["execution_id"]] = {"id": rec["execution_id"], "backend": "claude", "numbers": [num], "title": "",
                                      "status": "idle", "busy": False, "active_at": n}
    pages = oc_common.sub_session_pages([
        {"name": "[ap:PG260A] 🟢 Sub-session 260-a · Residue + Board", "uuid": "u-260a"},
        {"name": "[ap:PG258B] 🔚 Sub-session 258-b · Residue + Board", "uuid": "u-258b"},
        {"name": "[ap:PG259A] 🔚 Sub-session 259-a · Residue + Board", "uuid": "u-259a"}])
    state = oc_managers.assemble((int(current), {"uuid": f"dock-{current}-0000"}), pages, convs,
                                 {"claude": True, "opencode": True},
                                 {"conversation": None, "backend": None, "manager": None, "numbers": []})

    async def fixed(**k):
        return state
    monkeypatch.setattr(oc_managers, "manager_state", fixed)
    real_read = env.wf.read_note

    async def read_note(handle):
        if handle == "u-258b":
            return "page", "- **Sub-Dock:** `5ab0d0c0-0000-4000-8000-000000000258` (Manager-Session-258-b)"
        return await real_read(handle)
    monkeypatch.setattr(env.wf, "read_note", read_note)
    return ids


def test_manager_targets_still_need_a_conversation_and_refuse_folded_pages(steer_env, monkeypatch):
    managers(steer_env, monkeypatch)
    state = asyncio.run(oc_managers.manager_state())
    state["conversations"] = {cid: c for cid, c in state["conversations"].items() if c["numbers"] != ["259-a"]}
    code, out = steer(steer_env, program=None, manager="259-a", session="258-b")
    assert code == 1 and "no conversation carries Manager-Session-259-a" in out
    code, out = steer(steer_env, program=None, manager="257-z", session="260")
    assert code == 1 and "a folded page cannot be reopened" in out
    assert steer_env.host.sent == [] and steer_env.host.steered == []


# ------------------------------------------------------------------------------------ the seal, both backends

def test_a_seal_refused_for_a_busy_claude_seat_names_the_hosts_own_reasons(env, monkeypatch):
    """Program Core decides which member is busy (test_oc_seal); the refusal's words for a busy Claude member are the
    host's own, read from its record (oc_claude.busy_reasons), a scheduled recovery's cancel line included; a host that
    does not answer then leaves the verdict standing without them."""
    eid, rec = conductor(env)
    seat = live(11, role="worker", program=PROG, owning_conductor=eid, last_input_uuid="m1",
                native_session_state="running")
    env.host.records[seat["execution_id"]] = seat
    member = SimpleNamespace(id=seat["execution_id"], backend="claude")
    assert "native turn running" in oc_seal._why_busy(member)
    seat.update(native_session_state="idle", pending_recovery="rec-3")       # a recovery would wake it later
    assert "seat cancel" in oc_seal._why_busy(member) and "rec-3" in oc_seal._why_busy(member)
    assert oc_seal._why_busy(SimpleNamespace(id="ses_x", backend="opencode")) == ""

    def absent(*a, **k):
        raise oc_backend.SeatError("❌ no Claude host", oc_backend.EXIT_NO_HOST)
    monkeypatch.setattr(oc_claude, "connect", absent)
    assert oc_seal._why_busy(member) == ""


# ------------------------------------------------------------------------------------ the preflight

def run_report(fn, *a, **k) -> tuple[oc_preflight.Report, str]:
    r, out = oc_preflight.Report(), io.StringIO()
    with redirect_stdout(out):
        fn(r, *a, **k)
    return r, out.getvalue()


def prior(env, sessions=(), *, status_ok=True, status=None, who=None) -> tuple[oc_preflight.Report, str]:
    from fixtures.w1_fixtures import registry_rows
    rows = registry_rows(env.wf.note)
    r, out = oc_preflight.Report(), io.StringIO()
    with redirect_stdout(out), patch.object(oc_managers, "caller_identity", return_value=who or UNKNOWN):
        asyncio.run(oc_preflight.prior_session(r, PROG, rows, model=None, oc_up=True, by_id={s["id"]: s for s in sessions},
                                               sessions=list(sessions), status_ok=status_ok, status=status or {}))
    return r, out.getvalue()


@pytest.mark.parametrize("change", [{"kind": "worker"}, {"program": "[ap:OTHER1]"}, {"conversation": "ses_someone"}])
def test_preflight_does_not_exempt_anyone_else_from_the_busy_prior_check(env, change):
    sid, rec = conductor(env)
    rec.update(native_session_state="running", primary_turn_open=True)
    who = {"kind": "conductor", "program": PROG, "conversation": sid, **change}
    r, out = prior(env, who=who)
    assert r.fail == 1 and "not counted" not in out and "❌ prior conductor -002" in out


def test_a_claude_cast_row_must_name_its_level_and_be_admitted(monkeypatch):
    r, out = run_report(oc_preflight.thinking_level_check, "cast impl · opus55", "opus55", "", seat=False)
    assert r.fail == 1 and "NOT NAMED (Claude Code)" in out and r.claude == ["cast impl · opus55"]
    r, out = run_report(oc_preflight.thinking_level_check, "cast impl · opus55", "opus55", "xhigh", seat=False)
    assert r.fail == 0 and "→ Claude Code on Max" in out and "claude-opus-5-5 · xhigh" in out
    r, out = run_report(oc_preflight.thinking_level_check, "cast spec · fable51", "fable51", "high", seat=False)
    assert r.fail == 0 and "→ Claude Code on Max" in out and "claude-fable-5-1 · high" in out   # Fable on Max
    r, out = run_report(oc_preflight.thinking_level_check, "cast spec · fable52-xhigh", "fable52-xhigh", "xhigh", seat=False)
    assert r.fail == 0 and "→ Claude Code on Max" in out and "claude-fable-5-2 · xhigh" in out
    r, out = run_report(oc_preflight.thinking_level_check, "cast audit · opus55-or", "opus55-or", "", seat=False)
    assert r.fail == 0 and r.claude == [] and "NOT NAMED" in out               # OpenRouter twin: OpenCode, a note
    monkeypatch.setenv("OC_CLAUDE_BACKEND", "opencode")
    r, out = run_report(oc_preflight.thinking_level_check, "helpers", "quick-opus55-high", "high", seat=True)
    assert r.fail == 1 and "exists only in Claude Code" in out


def test_the_conductor_model_routes_and_needs_a_level():
    r, out = run_report(oc_preflight.conductor_route, "anthropic/claude-opus-5-5", None)
    assert r.fail == 1 and "no thinking level" in out and r.claude
    r, out = run_report(oc_preflight.conductor_route, "anthropic/claude-opus-5-5", "xhigh")
    assert r.fail == 0 and "Claude Code on Max" in out
    r, out = run_report(oc_preflight.conductor_route, "openai/gpt-6.1-sol", "high")
    assert r.fail == 0 and r.claude == [] and "runs on OpenCode" in out


def test_the_claude_host_and_the_quota_guard(tmp_path, monkeypatch):
    host = FakeHost(tmp_path)
    monkeypatch.setattr(oc_claude, "connect", lambda *a, **k: host)

    def checked() -> tuple[oc_preflight.Report, str]:
        r = oc_preflight.Report()
        r.claude.append("cast impl · opus55")
        out = io.StringIO()
        with redirect_stdout(out):
            oc_preflight.check_claude_host(r)
        return r, out.getvalue()
    r, out = checked()
    assert r.fail == 0 and "✅ Claude host" in out and "✅ Max quota guard admits a launch" in out
    frame = {"status": "allowed", "unifiedWindows": {"seven_day": {"utilization": .98, "resetsAt": 4_000_000_000}}}
    host.records[eid_of(3)] = live(3, last_rate_limit_info=frame, last_rate_limit_cursor="id:4")
    r, out = checked()
    assert r.fail == 1 and "❌ Max quota guard" in out and "seven-day" in out

    def absent(*a, **k):
        raise oc_backend.SeatError("❌ no Claude host at /x (FileNotFoundError)", oc_backend.EXIT_NO_HOST)
    monkeypatch.setattr(oc_claude, "connect", absent)
    r, out = checked()
    assert r.fail == 1 and "❌ Claude host" in out


# ------------------------------------------------------------------------------------ the host gap (warm restart)

class QueueHost:
    """The host behind oc_steer.claude_queue: scripted answers, and every call's transport policy recorded."""

    def __init__(self, answers):
        self.answers, self.calls, self.health = list(answers), [], {}

    def call(self, method, **params):
        self.calls.append((method, params))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def host_gap() -> oc_backend.SeatError:
    """The exact refusal a host restart gives a fast lap: no socket to connect to, nothing written."""
    return oc_backend.SeatError("❌ no Claude host at /tmp/x/host.sock (FileNotFoundError)", oc_backend.EXIT_NO_HOST)


def turn(open_: bool) -> dict:
    return live(1, role="conductor", last_input_uuid="m1", primary_turn_open=open_,
                native_session_state="running" if open_ else "idle")


def test_claude_target_waits_out_a_host_restart(steer_env, monkeypatch):
    eid, _ = conductor(steer_env)
    seen = {}
    fake = steer_env.host

    def connect(*args, **kw):
        seen.update(kw)
        return fake

    monkeypatch.setattr(oc_claude, "connect", connect)
    target = oc_steer.claude_target(eid)
    assert target["id"] == eid and target["host"] is fake
    assert seen == {"require_seats": False, "wait": True}


# ------------------------------------------------------- only_if_idle passed through (oc_ask's question, piece 5)

class SendOnly:
    """A host that takes one Send: `health` decides whether it advertises send_only_if_idle; `refuse` is raised."""

    def __init__(self, tmp_path, health, refuse=None):
        self.socket_path, self.health, self.refuse, self.sends = tmp_path / "h.sock", health, refuse, []

    def call(self, method, *, wait=None, **params):
        assert method == "send"
        self.sends.append(params)
        if self.refuse:
            raise self.refuse
        return {"message_uuid": params["mid"], "acknowledged": True}


def test_deliver_and_claude_send_pass_only_if_idle_only_to_a_host_that_advertises_it(tmp_path):
    old, new = SendOnly(tmp_path, {}), SendOnly(tmp_path, {"send_only_if_idle": 1})
    oc_claude.deliver(old, "cc-1", 1, "q", only_if_idle=True)               # an older host: today's exact call
    oc_claude.deliver(new, "cc-1", 1, "q")                                  # no parameter: today's exact call
    oc_steer.claude_send(new, "cc-1", "open", {"generation": 1}, "q", only_if_idle=True, out=lambda *a: None)
    assert "only_if_idle" not in old.sends[0] and "only_if_idle" not in new.sends[0]
    assert new.sends[1]["only_if_idle"] is True
    busy = oc_backend.SeatBusy("❌ Claude host send: SendBusy: busy: own_turn: working on its own turn", "own_turn")
    with pytest.raises(oc_backend.SeatBusy) as caught:
        oc_claude.deliver(SendOnly(tmp_path, {"send_only_if_idle": 1}, busy), "cc-1", 1, "q", only_if_idle=True)
    assert caught.value.reason == "own_turn" and caught.value.exit_code == 4 and "nothing was delivered" in str(caught.value)


def test_the_hosts_sendbusy_reply_is_seatbusy_and_every_other_busy_stays_a_seaterror(tmp_path):
    from claude_headless.client import HostError
    from claude_headless.errors import RETRY_ACTIVE, SEND_BUSY

    class Refusing:
        def __init__(self, text, *, code=None, extra=None):
            self.text, self.code, self.extra = text, code, extra

        def call(self, method, **params):
            raise HostError(self.text, code=self.code, extra=self.extra)
    typed = oc_backend.HostConnection(tmp_path / "h.sock",
        Refusing("SendBusy: busy: wake_due: a wake-up turn is due", code=SEND_BUSY, extra={"reason": "wake_due"}))
    with pytest.raises(oc_backend.SeatBusy) as caught:
        typed.call("send", execution_id="cc-1")
    assert caught.value.reason == "wake_due" and isinstance(caught.value, oc_backend.SeatError)
    plain = oc_backend.HostConnection(tmp_path / "h.sock",
        Refusing("RuntimeError: busy: native retry unsettled", code=RETRY_ACTIVE))
    with pytest.raises(oc_backend.SeatError) as caught:
        plain.call("send", execution_id="cc-1")
    assert not isinstance(caught.value, oc_backend.SeatBusy) and caught.value.exit_code == oc_backend.EXIT_ERROR


# ------------------------------------------------------------------------------------ Dan's words, the Manager's reading


def test_manager_header_fields_handles_records_without_target_or_optional_keys():
    """C2 Leg 3 regression: direct callers passing minimal manager dicts without `target` or optional keys never crash."""
    label, warns, rec, extra = oc_steer._manager_header_fields(
        {"message": "Notice", "header": [], "kind": "notice"}, "Manager-Session-260", "Native Manager",
    )
    assert label == "Manager-Session-260" and warns == [] and rec is None and extra == []

    label, _, _, _ = oc_steer._manager_header_fields({}, "", "Native Manager")
    assert label == "Native Manager"

    label, _, _, _ = oc_steer._manager_header_fields({"target": "Manager-Session-260"}, "", None)
    assert label == "Manager-Session-260"

    label, _, _, _ = oc_steer._manager_header_fields({"target": "260-a"}, "Manager-Session-260-a", None)
    assert label == "Manager-Session-260-a"

    label, _, _, _ = oc_steer._manager_header_fields({"inbox_item": 7}, "Inbox-001", None)
    assert label == "Inbox-001 📥7"

    label, warns, rec, extra = oc_steer._manager_header_fields(
        {"header": ["⚠️ stale", "record: in Dock", "conversation: live"]}, "Manager-Session-260", None,
    )
    assert label == "Manager-Session-260" and warns == ["⚠️ stale"] and rec == "in Dock" and extra == ["conversation: live"]
