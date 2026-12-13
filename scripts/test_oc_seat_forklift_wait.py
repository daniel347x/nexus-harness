"""Every Manager fork's one doorbell, offline (UnitSpec [ap:MAUHDF] P6 with CF-02 and CF-10, contract [ap:NO3P6I]
§2.7): `fork_wait` (the one call's, and `oc_seat wait --fork cc-…`, alias --forklift) over a fake host, a fake OpenCode,
a scripted wait and a fake doorbell registry. Phase 1 watches the fork; its Conductors are found once, only by their
`launched_by` label, and count once ignited: none rings now, cleanly; one quick program by its doorbell (phase 2
watches it under its own Bell with --doorbell program); two or more ring once with every launch line. Whole final
messages, lookup-time handover and the remaining phase-2 budget. No registry is ever read. No host, no network."""
import json
import os
import sys
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

import oc_backend
import oc_claude
import oc_doorbell
import oc_seat
from engine.seats import forks as fork_reports
from engine.store import Store

FORK = f"cc-{uuid.UUID(int=100)}"
MANAGER_ID = f"cc-{uuid.UUID(int=2)}"
CALLER = oc_doorbell.Caller("cc-" + str(uuid.UUID(int=1)), "claude", 1.0, "Manager-Session-219")


def commit_report(fork=FORK, *, route="done", receipt="[ap:RECEIPT]", fork_kind="quick_fork",
                  ring_mode=None, ring_reason=None, pending=None, pending_reason=None, summary=None,
                  programs=(), human=None, version=None):
    """Seed one committed seats_fork_reports row in the test's own engine store, typed field by field."""
    with Store.open() as store:
        return fork_reports.ForkReports(store).record(
            fork, manager_session_num=219, manager_session_id=MANAGER_ID, fork_kind=fork_kind,
            route_kind=route, route_summary=summary, ring_mode=ring_mode, ring_reason=ring_reason,
            receipt_ap=receipt, human_page_ap=human, pending_program_ap=pending, pending_reason=pending_reason,
            programs=list(programs), expected_version=version)


class Host:
    """The host's `list` and `state`, with a call log (a registry read would show up as another method)."""

    def __init__(self, rows=(), states=None):
        self.rows, self.states, self.calls = list(rows), dict(states or {}), []

    def call(self, method, **params):
        self.calls.append(method)
        if method == "list":
            return [dict(r) for r in self.rows]
        if method == "state":
            return dict(self.states.get(params["execution_id"], {"execution_id": params["execution_id"]}))
        raise AssertionError(f"unexpected host call {method}")


def conductor(n, *, quick=True, by=FORK, ignited=True):
    """A Claude Conductor's host row and state."""
    eid = f"cc-{uuid.UUID(int=n)}"
    row = {"execution_id": eid, "role": "conductor", "program": f"[ap:ROOT{n:02d}]",
           "labels": {"kind": "conductor", "quick_program": quick, "launched_by": by, "registry_n": 1}}
    return row, {"execution_id": eid, "last_input_uuid": "m1" if ignited else None}


class Registry:
    """oc_doorbell's registry, faked: armed Bells, refusals and handovers by target."""

    def __init__(self, refuse=(), handed=()):
        self.refuse, self.handed, self.armed, self.log = set(refuse), set(handed), {}, []

    def arm(self, target, caller, keep_others=False, force=False):
        self.log.append(("arm", target))
        bell = FakeBell(self, target, refused=target in self.refuse)
        if not bell.refused:
            self.armed[target] = bell
        return bell


class FakeBell:
    def __init__(self, registry, target, refused):
        self.registry, self.target, self.refused = registry, target, refused
        self.lines = [f"🔕 doorbell on {target} HANDED OVER (refused)"] if refused else []

    def handed_over(self):
        return f"🔕 doorbell on {self.target} HANDED OVER" if self.target in self.registry.handed else None

    def disarm(self):
        if not self.refused:
            self.registry.log.append(("disarm", self.target))
            self.registry.armed.pop(self.target, None)


class Waits:
    """wait_any, scripted by target: checks the Bell first (exit 9), as oc_claude.wait and do_wait do."""

    def __init__(self, codes, registry=None, final=None):
        self.codes, self.registry, self.calls, self.final = dict(codes), registry, [], final

    def __call__(self, sid, max_s, superseded=None, tail=None, result_text=None):
        self.calls.append((sid, max_s, None if self.registry is None else sorted(self.registry.armed), tail))
        if superseded and superseded():
            return oc_backend.EXIT_HANDED_OVER
        if result_text is not None:
            result_text.append(self.final or
                               "[ap:RECEIPT]\nROUTE: PROCEED\nWorker: cc-worker · fork of the Manager\n"
                               "Programs:\n- none · The fork completed its own job.")
        return self.codes[sid]


class Notes:
    """The light Workflowy client, faked: only read_note, on the root notes it is given; a read is logged."""

    def __init__(self, notes, log):
        self.notes, self.log = notes, log

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def read_note(self, handle):
        self.log.append(handle)
        if handle not in self.notes:
            raise RuntimeError("unreadable")
        return "root", self.notes[handle]


def quick_note(state="done", result="[ap:LEG2]"):
    """A quick program root's note: policy and quick_state in one fence, as oc_quick writes it."""
    return ("```yaml\npolicy:\n  profile: quick\n  job: \"[ap:JOB1]\"\n\nquick_state:\n"
            f"  state: {state}\n  result: {json.dumps(result) if result else 'null'}\n```\n")


@pytest.fixture
def world(monkeypatch):
    """A fake host (no Conductors yet), an OpenCode with no sessions, a registry; no registry read (the SDK client
    refuses every use); the light client reads only the root notes in `notes` (quick_result's line)."""
    state = {"host": Host(), "sessions": [], "messages": {}, "inbox": {}, "registry": Registry(), "notes": {},
             "reads": [], "opencode": {}}
    monkeypatch.setattr(oc_claude, "connect", lambda *a, **k: state["host"])
    monkeypatch.setattr(oc_seat, "oc_sessions", lambda: state["sessions"])
    monkeypatch.setattr(oc_seat, "oc_messages", lambda sid: state["messages"].get(sid, []))
    monkeypatch.setattr(oc_seat, "oc_inbox", lambda sid: state["inbox"].get(sid, []))
    monkeypatch.setattr(oc_seat, "oc_get", lambda path, **k: state["opencode"][path.rsplit("/", 1)[-1]])
    monkeypatch.setattr(oc_doorbell, "arm", lambda target, caller, **k: state["registry"].arm(target, caller, **k))

    def no_workflowy(*a, **k):
        raise AssertionError("a forklift's doorbell reads no registry (no Workflowy)")
    monkeypatch.setattr(oc_seat, "Workflowy", no_workflowy)
    monkeypatch.setattr(oc_seat, "WorkflowyHTTP", lambda: Notes(state["notes"], state["reads"]))
    # quick_result first asks the existing Room program-kind seam, then reads the authored result note.
    # Fork-report reads still use the real Room constructor and the isolated committed SQLite rows.
    from engine.room import Room
    monkeypatch.setattr(Room, "open", lambda: SimpleNamespace(
        program=lambda root: {"ok": True, "data": {"kind": "quick"}},
        holder=lambda *args, **kwargs: {"ok": False, "error": {"code": "not_found"}},
        store=SimpleNamespace(close=lambda: None)))
    return state


def run(world, monkeypatch, codes, *, doorbell=None, max_s=3000, caller=CALLER, final=None, sleep=None,
        clock=time.monotonic):
    waits = Waits(codes, world["registry"], final=final)
    monkeypatch.setattr(oc_seat, "wait_any", waits)
    code = oc_seat.fork_wait(FORK, doorbell=doorbell, max_s=max_s, caller=caller, sleep=sleep, clock=clock)
    return code, waits


def add(world, *conductors):
    for row, st in conductors:
        world["host"].rows.append(row)
        world["host"].states[row["execution_id"]] = st


def steered(monkeypatch, result, *, pending=True):
    """fork_wait on a committed STEERED row, with the inbox filing faked → (exit code, what was filed).

    The final message is display evidence only; the committed pending fields are the routing authority."""
    import oc_inbox_agent
    filed = {}
    commit_report(route="steered", summary="The receiving Conductor owns it.",
                  pending="[ap:PROG1]" if pending else None,
                  pending_reason=("Conductor -212 still owns its disposition and any declined launch."
                                  if pending else None),
                  programs=[{"program_ap": "[ap:PROG1]", "disposition": "engaged", "note": "The named program"}])

    def pending_relay(receipt, text, *, program=None, recommends=None):
        filed.update(receipt=receipt, program=program, text=text)
        if isinstance(result, Exception):
            raise result
        return result

    def wait(sid, maximum, superseded=None, tail=None, result_text=None):
        result_text.append("[ap:RECEIPT]\nROUTE: STEERED → [ap:PROG1] display only\n"
                           "Conductor -212 still owns its disposition and any declined launch.\n"
                           "Worker: cc-worker · fork of the Manager\nPrograms:\n"
                           "- engaged [ap:PROG1] · The named program · Sent the request.\n")
        return 0

    monkeypatch.setattr(oc_inbox_agent, "pending_relay", pending_relay)
    monkeypatch.setattr(oc_seat, "wait_any", wait)
    return oc_seat.fork_wait(FORK, doorbell="launch", max_s=60, caller=CALLER), filed


def test_a_pending_steer_is_held_for_the_batch_and_nothing_is_woken(world, monkeypatch, capsys):
    """The engine's keeper sends the batch that carries it: the fork's doorbell wakes no one (S-D: the dead tick wake,
    `_wake_inbox_tick`, is gone)."""
    code, filed = steered(monkeypatch, {"filed": True, "n": 7, "urgent": False})
    out = capsys.readouterr().out
    assert code == 0 and not hasattr(oc_seat, "_wake_inbox_tick")
    assert filed["receipt"] == "[ap:RECEIPT]" and filed["program"] == "[ap:PROG1]"
    assert "nobody has launched" in filed["text"] and oc_seat.PENDING_OWNER in filed["text"]
    assert "Its route: Conductor -212 still owns its disposition" in filed["text"]
    assert "pending relay held as 📥7 for the inbox's batch" in out


def test_a_delivered_pending_route_is_filed_and_an_absorbed_one_is_not(world, monkeypatch, capsys):
    assert steered(monkeypatch, {"filed": True, "n": 9, "urgent": False})[1]
    capsys.readouterr()
    code, filed = steered(monkeypatch, {"filed": True, "n": 10, "urgent": False}, pending=False)
    assert code == 0 and filed == {} and "📥" not in capsys.readouterr().out


@pytest.mark.parametrize("result, why", [
    ({"filed": False, "why": "stopped"}, "no inbox covers"),
    (RuntimeError("unreadable state"), "pending relay not filed"),
])
def test_without_a_covering_inbox_the_pending_line_is_the_managers_now_and_moves_no_launch(
        world, monkeypatch, capsys, result, why):
    code, _ = steered(monkeypatch, result)
    out = capsys.readouterr().out
    assert code == 0 and why in out and "this pending line is yours in this wake" in out
    assert oc_seat.PENDING_OWNER in out
    assert "stays its Conductor's even late" in out and "only after telling that Conductor by steer" in out


def test_a_fork_that_did_the_job_itself_rings_now_and_cleanly(world, monkeypatch, capsys):
    """[ap:872WY3] §1 item 7: "ended, no launched Conductor, route PROCEED" was needs attention; it is a clean
    outcome, whichever doorbell the call carries, once the report is committed."""
    commit_report()
    for doorbell in (None, "launch", "program"):
        code, waits = run(world, monkeypatch, {FORK: 0}, doorbell=doorbell)
        assert code == 0 and code.headline == "🍴 fork done: [ap:RECEIPT]"
        assert [w[0] for w in waits.calls] == [FORK]
        out = capsys.readouterr().out
        assert "needs attention" not in out and "read [ap:" not in out
        assert world["registry"].log[-2:] == [("arm", FORK), ("disarm", FORK)]
    commit_report(fork_kind="forklift", version=1)
    final = ("[ap:RECEIPT]\nROUTE: PROCEED\nWorker: cc-x · forklift of Manager-Session-219 (cc-m)\n"
             "Programs:\n- none · The fork did the work itself.\n")
    code, _ = run(world, monkeypatch, {FORK: 0}, final=final)
    assert code == 0 and code.headline.startswith("🚜 forklift done: ")   # the hint keeps its word


@pytest.mark.parametrize("fork", [FORK, "ses_fork"])
@pytest.mark.parametrize("body", [
    "\nThe quick program is running.\n\nROUTE: PROCEED+NOTE\nComparison.\nWorker: test worker\n",
    "\nThe independent audit is running. Its answer will arrive when the program stops.\n",
])
def test_healthy_restated_final_reports_need_no_adjacent_or_mandatory_metadata(
        world, monkeypatch, fork, body):
    """Observed healthy Claude layouts, using invented display content on both native wait routes."""
    commit_report(fork)
    report = "\n\n[ap:RECEIPT]\n" + body + "\nPrograms:\n- none · The fork answered directly."

    def wait(sid, maximum, superseded=None, tail=None, result_text=None):
        result_text.append(report)
        return 0
    monkeypatch.setattr(oc_seat, "wait_any", wait)
    monkeypatch.setattr(oc_seat, "launched_conductors", lambda *_: ([], None))
    assert oc_seat.fork_wait(fork, doorbell="auto", max_s=1, caller=None) == 0


@pytest.mark.parametrize("route,kind,words", [("STEERED → [ap:OTHER] (absorbed)", "steered", "steered"),
                                              ("WAITING for the named merge", "waiting", "waiting"),
                                              ("ASK DAN", "ask_dan", "asking Dan")])
@pytest.mark.parametrize("fork", [FORK, "ses_fork"])
def test_reported_no_launch_routes_are_clean_and_outcome_first(world, monkeypatch, capsys, route, kind, words, fork):
    commit_report(fork, route=kind, summary="The receiving Conductor owns it.")

    def wait(sid, maximum, superseded=None, tail=None, result_text=None):
        result_text.append(f"[ap:RECEIPT]\nROUTE: {route}\nThe receiving Conductor owns it.\n"
                           "Worker: cc-worker · fork of the Manager\nPrograms:\n"
                           "- engaged [ap:OTHER] · The receiving program · It owns the request.")
        print("Native wait details.")
        return 0
    monkeypatch.setattr(oc_seat, "wait_any", wait)
    monkeypatch.setattr(oc_seat, "launched_conductors", lambda *_: ([], None))
    code = oc_doorbell.manager_notice(
        lambda: oc_seat.fork_wait(fork, doorbell="program", max_s=60, caller=CALLER),
        manager=True, target=fork)
    out = capsys.readouterr().out
    assert code == 0 and out.startswith(f"🍴 fork {words}:")
    assert "[ap:RECEIPT]" in out and "failed" not in out and "failure" not in out
    assert "needs attention" not in out and "Native wait details." in out
    assert not world["registry"].armed


@pytest.mark.parametrize("text", ["", "  \n", "Created by forklift.", "ROUTE: STEERED → [ap:OTHER]",
                                  "**Reading plan (Round 1):**",
                                  "[ap:RECEIPT]\nReading plan: read the packet, then report.",
                                  "[ap:RECEIPT]\nPrograms:\n",
                                  "[ap:RECEIPT]\nROUTE: STEERED → [ap:OTHER]\nRING: AT END · routine"])
def test_a_final_message_alone_never_rings_success(world, monkeypatch, text):
    """A display message is never a report, however much ROUTE, Programs or RING prose it carries."""
    def wait(*args, result_text=None, **kwargs):
        result_text.append(text)
        return 0
    monkeypatch.setattr(oc_seat, "wait_any", wait)
    assert oc_seat.fork_wait(FORK, doorbell="program", max_s=0, caller=CALLER) == oc_backend.EXIT_ATTENTION


@pytest.mark.parametrize("code,expected", [(4, 4), (5, 5)])
def test_the_waits_own_failure_code_is_kept(world, monkeypatch, code, expected):
    def wait(*args, result_text=None, **kwargs):
        result_text.append("[ap:RECEIPT]\nROUTE: STEERED → [ap:OTHER]")
        return code
    monkeypatch.setattr(oc_seat, "wait_any", wait)
    assert oc_seat.fork_wait(FORK, doorbell="program", max_s=0, caller=CALLER) == expected


def test_a_committed_report_rings_success_even_with_a_plain_display_message(world, monkeypatch, capsys):
    commit_report(receipt="[ap:RECEIPT]", route="done", programs=[
        {"disposition": "none", "program_ap": None, "note": "The fork completed the job itself."}])
    plain = "plain text with no receipt, route, Worker, Programs or RING lines"

    def wait(*args, result_text=None, **kwargs):
        print(plain)                                  # the native wait owns printing its display text
        result_text.append(plain)
        return 0
    monkeypatch.setattr(oc_seat, "wait_any", wait)
    code = oc_seat.fork_wait(FORK, doorbell="program", max_s=0, caller=CALLER)
    assert code == 0 and code.headline == "🍴 fork done: [ap:RECEIPT]"
    assert plain in capsys.readouterr().out


def test_an_unreadable_committed_store_is_attention_with_no_ring(world, monkeypatch, capsys):
    """The Room lookup is the authority: a store that cannot be read is attention, never a prose fallback."""
    engine = Path(os.environ["OC_ENGINE_DIR"])
    engine.mkdir(parents=True, exist_ok=True)
    (engine / "engine.sqlite3").write_bytes(b"this is not a SQLite database")
    code, waits = run(world, monkeypatch, {FORK: 0})
    assert code == oc_backend.EXIT_ATTENTION and not isinstance(code, oc_doorbell.Outcome)
    out = capsys.readouterr().out
    assert "committed seats_fork_reports row could not be read" in out
    assert "seat report" in out and "import-inflight" in out
    assert [w[0] for w in waits.calls] == [FORK]
    assert world["registry"].log == [("arm", FORK), ("disarm", FORK)]


def test_a_quick_conductor_moves_the_bell_to_it_and_rings_when_it_stops(world, monkeypatch, capsys):
    commit_report()
    row, st = conductor(7)
    add(world, (row, st))
    cid = row["execution_id"]
    code, waits = run(world, monkeypatch, {FORK: 0, cid: 0}, doorbell="program")
    assert code == 0 and [w[0] for w in waits.calls] == [FORK, cid]
    assert waits.calls[1][2] == [cid]                       # during phase 2 only the Conductor's Bell is armed
    assert world["registry"].log == [("arm", FORK), ("disarm", FORK), ("arm", cid), ("disarm", cid)]
    out = capsys.readouterr().out
    assert f"🚀 launched: {cid} · [ap:ROOT07] · quick\n" in out and "read [ap:" not in out
    assert all(w[3] == oc_seat.FORK_RESULT_TAIL == 20000 for w in waits.calls)


@pytest.mark.parametrize("doorbell", [None, "launch", "program"])
def test_a_full_program_or_doorbell_launch_rings_at_the_launch(world, monkeypatch, capsys, doorbell):
    commit_report()
    full, _ = conductor(8, quick=False)
    add(world, (full, _))
    code, waits = run(world, monkeypatch, {FORK: 0}, doorbell=doorbell)
    assert code == 0 and len(waits.calls) == 1
    assert ("a full program's doorbell rings at its launch only" in capsys.readouterr().out) is (doorbell != "launch")
    world["host"] = Host()
    quick, st = conductor(9)
    add(world, (quick, st))
    monkeypatch.setattr(oc_claude, "connect", lambda *a, **k: world["host"])
    code, waits = run(world, monkeypatch, {FORK: 4}, doorbell="launch")   # an actual failed fork stays loud after launch
    assert code == 4 and len(waits.calls) == 1


def test_a_quick_programs_default_doorbell_rings_at_its_launch_when_the_report_commits_no_ring(
        world, monkeypatch, capsys):
    commit_report(ring_mode=None)
    row, st = conductor(20)
    add(world, (row, st))
    cid = row["execution_id"]
    code, waits = run(world, monkeypatch, {FORK: 0})            # the default is auto; this report commits no ring mode
    assert code == 0 and [w[0] for w in waits.calls] == [FORK]
    assert world["registry"].log == [("arm", FORK), ("disarm", FORK)] and not world["registry"].armed
    out = capsys.readouterr().out
    assert f"🚀 launched: {cid} · [ap:ROOT20] · quick" in out
    assert "🔔 its committed ring mode: NOW" in out
    assert "🛎️ No doorbell (" in out           # nothing watches the program
    assert f"oc_seat.sh wait {cid} --max 3000 --tail 20000`" in out


@pytest.mark.parametrize("doorbell", [None, "program"])
def test_two_programs_ring_once_now_with_every_launch_line_and_one_claude_plus_one_sol_counts_as_two(
        world, monkeypatch, capsys, doorbell):
    commit_report(ring_mode="at_end", ring_reason="routine")
    (a, sa), (b, sb) = conductor(10), conductor(11, quick=False)
    add(world, (a, sa), (b, sb))
    final = ring_report("RING: AT END · routine\n")
    code, waits = run(world, monkeypatch, {FORK: 0}, doorbell=doorbell, final=final)
    assert code == 0 and [w[0] for w in waits.calls] == [FORK]             # no AT END wait follows several
    assert code.headline == (f"🚜 forklift launched 2 programs: [ap:ROOT10] · {a['execution_id']}; "
                             f"[ap:ROOT11] · {b['execution_id']}")
    out = capsys.readouterr().out
    assert f"🚀 launched: {a['execution_id']} · [ap:ROOT10] · quick\n" in out
    assert f"🚀 launched: {b['execution_id']} · [ap:ROOT11] · full\n" in out
    assert "🛎️ No doorbell (" in out and f"oc_seat.sh wait {a['execution_id']}" in out   # the unwatched quick one
    assert f"oc_seat.sh wait {b['execution_id']}" not in out
    world["host"] = Host()
    add(world, conductor(12))
    monkeypatch.setattr(oc_claude, "connect", lambda *a, **k: world["host"])
    world["sessions"] = [{"id": "ses_sol1", "metadata": {"kind": "conductor", "launched_by": FORK,
                                                         "program": "[ap:ROOT99]", "quick_program": True}}]
    world["messages"] = {"ses_sol1": [{"type": "user", "text": "ignition"}]}
    code, _ = run(world, monkeypatch, {FORK: 0}, doorbell=doorbell)       # CF-10
    assert code == 0 and code.headline.startswith("🚜 forklift launched 2 programs: [ap:ROOT12]")
    assert "🚀 launched: ses_sol1 · [ap:ROOT99] · quick" in capsys.readouterr().out


def test_a_sol_conductor_is_found_by_its_opencode_metadata(world, monkeypatch, capsys):
    commit_report()
    world["sessions"] = [{"id": "ses_other", "metadata": {"kind": "conductor", "launched_by": "cc-someone-else"}},
                         {"id": "ses_sol1", "metadata": {"kind": "conductor", "launched_by": FORK,
                                                         "program": "[ap:ROOT99]", "quick_program": True}}]
    world["inbox"] = {"ses_sol1": [{"id": "msg_1"}]}                 # its ignition, accepted, not yet in the history
    code, waits = run(world, monkeypatch, {FORK: 0, "ses_sol1": 0}, doorbell="program")
    assert code == 0 and [w[0] for w in waits.calls] == [FORK, "ses_sol1"]
    assert ("arm", "ses_sol1") in world["registry"].log
    assert "🚀 launched: ses_sol1 · [ap:ROOT99] · quick" in capsys.readouterr().out


def test_an_unreadable_runtime_rings_now_cleanly_and_says_so(world, monkeypatch, capsys):
    """Its committed report is present; the runtime lookup gap is said and the committed dispositions follow."""
    commit_report(programs=[{"program_ap": "[ap:ROOT13]", "disposition": "engaged", "note": "the parser rewrite"}])
    def down():
        raise ConnectionRefusedError("connection refused")
    monkeypatch.setattr(oc_seat, "oc_sessions", down)
    code, _ = run(world, monkeypatch, {FORK: 0})
    assert code == 0 and code.headline.startswith("🍴 fork done: ")
    out = capsys.readouterr().out
    assert ("⚠️ could not check every runtime for programs this fork launched (connection refused): its "
            "committed program dispositions follow") in out
    assert "   engaged [ap:ROOT13] · the parser rewrite" in out
    assert "read [ap:" not in out
    add(world, conductor(13))                                  # a host match still launches; the gap is said
    row = world["host"].rows[0]
    code, waits = run(world, monkeypatch, {FORK: 0, row["execution_id"]: 0})
    assert code == 0 and "could not check every runtime" in capsys.readouterr().out

    def host_down(*a, **k):
        raise oc_backend.SeatError("❌ no usable Claude host", oc_backend.EXIT_NO_HOST)
    monkeypatch.setattr(oc_claude, "connect", host_down)
    code, _ = run(world, monkeypatch, {FORK: 0})
    assert code == 0 and "(❌ no usable Claude host)" in capsys.readouterr().out


def test_max_in_either_phase_is_2_with_the_exact_re_arm(world, monkeypatch, capsys):
    commit_report()
    code, _ = run(world, monkeypatch, {FORK: 2}, max_s=60, doorbell="launch")
    assert code == 2
    assert f"oc_seat.sh wait --fork {FORK} --doorbell launch --max 60`" in capsys.readouterr().out
    row, st = conductor(14)
    add(world, (row, st))
    cid = row["execution_id"]
    for phase2_code in (2, 5):
        code, _ = run(world, monkeypatch, {FORK: 0, cid: phase2_code}, max_s=60, doorbell="program")
        assert code == phase2_code
        assert "🛎️ No doorbell (" in (out := capsys.readouterr().out)
        assert f"oc_seat.sh wait {cid} --max 60 --tail 20000`" in out         # the re-arm keeps the whole message
        assert "📌" not in out and world["reads"] == []                      # still running: no result line
    code, _ = run(world, monkeypatch, {FORK: 2}, max_s=60, doorbell="program")
    assert code == 2
    assert f"oc_seat.sh wait --fork {FORK} --doorbell program --max 60`" in capsys.readouterr().out


def test_a_forklift_still_running_after_its_launch_names_its_program(world, monkeypatch, capsys):
    """CF-02: at phase 1's exit 2 or 5 the Conductor already running is named with its own re-arm."""
    row, st = conductor(15)
    add(world, (row, st))
    cid = row["execution_id"]
    for code in (2, 5):
        assert run(world, monkeypatch, {FORK: code}, max_s=60)[0] == code
        out = capsys.readouterr().out
        assert f"oc_seat.sh wait --fork {FORK} --max 60`" in out
        assert f"a program it launched is already running: {cid} · [ap:ROOT15] · quick; its own re-arm: " \
               f"`oc.sh seat wait {cid} --max 60 --tail 20000`" in out


def test_superseded_is_9_and_unknown_is_5(world, monkeypatch, capsys):
    world["registry"].handed.add(FORK)
    assert run(world, monkeypatch, {FORK: 0})[0] == oc_backend.EXIT_HANDED_OVER
    assert "--fork " not in capsys.readouterr().out                      # no re-arm after a handover
    world["registry"] = Registry(refuse={FORK})
    code, waits = run(world, monkeypatch, {FORK: 0})
    assert code == oc_backend.EXIT_HANDED_OVER and waits.calls == []    # refused at the arm: nothing waited
    world["registry"] = Registry()
    assert run(world, monkeypatch, {FORK: 5})[0] == oc_backend.EXIT_UNKNOWN


def test_no_registry_is_ever_read(world, monkeypatch):
    commit_report()
    row, st = conductor(16)
    add(world, (row, st))
    run(world, monkeypatch, {FORK: 0, row["execution_id"]: 0})
    # The native session/card question is not the authored Workflowy program registry.
    assert set(world["host"].calls) == {"list", "state", "session"}


def test_a_conductor_never_ignited_is_4_and_never_waited_on(world, monkeypatch, capsys):
    commit_report()
    row, st = conductor(17, ignited=False)
    add(world, (row, st))
    code, waits = run(world, monkeypatch, {FORK: 0, row["execution_id"]: 0})
    assert code == oc_backend.EXIT_ATTENTION and [w[0] for w in waits.calls] == [FORK]
    out = capsys.readouterr().out
    assert f"its Conductor {row['execution_id']} was created but never ignited: its final message above says why" in out
    assert "read [ap:" not in out
    world["host"] = Host()
    monkeypatch.setattr(oc_claude, "connect", lambda *a, **k: world["host"])
    world["sessions"] = [{"id": "ses_sol2", "metadata": {"kind": "conductor", "launched_by": FORK,
                                                         "quick_program": True}}]
    world["messages"] = {"ses_sol2": [{"type": "assistant"}]}
    code, waits = run(world, monkeypatch, {FORK: 0, "ses_sol2": 0})
    assert code == oc_backend.EXIT_ATTENTION and [w[0] for w in waits.calls] == [FORK]


def test_phase_two_watches_the_conductors_own_bell(world, monkeypatch):
    """A newer Manager re-arming the Conductor's target closes this waiter (9); a refused phase-2 arm is 9; after
    phase 1 no Bell of this waiter remains on the fork's target."""
    commit_report()
    row, st = conductor(18)
    add(world, (row, st))
    cid = row["execution_id"]
    world["registry"].handed.add(cid)
    code, waits = run(world, monkeypatch, {FORK: 0, cid: 0}, doorbell="program")
    assert code == oc_backend.EXIT_HANDED_OVER and waits.calls[1][2] == [cid]
    world["registry"] = Registry(refuse={cid})
    code, waits = run(world, monkeypatch, {FORK: 0, cid: 0}, doorbell="program")
    assert code == oc_backend.EXIT_HANDED_OVER and [w[0] for w in waits.calls] == [FORK]
    assert world["registry"].log == [("arm", FORK), ("disarm", FORK), ("arm", cid)] and not world["registry"].armed


def test_a_caller_that_is_not_a_manager_waits_unregistered(world, monkeypatch):
    commit_report()
    row, st = conductor(19)
    add(world, (row, st))
    code, waits = run(world, monkeypatch, {FORK: 0, row["execution_id"]: 0}, caller=None, doorbell="program")
    assert code == 0 and world["registry"].log == [] and [w[0] for w in waits.calls] == [FORK, row["execution_id"]]


@pytest.mark.parametrize("flag", ["--fork", "--forklift"])
@pytest.mark.parametrize("doorbell", ["auto", "launch", "program"])
def test_wait_fork_is_the_re_arm_and_forklift_its_alias(world, monkeypatch, doorbell, flag):
    """`oc_seat wait --fork cc-… [--doorbell auto|launch|program] --max N` → fork_wait; it never forks."""
    seen = []
    monkeypatch.setattr(oc_seat, "fork_wait", lambda fork, **k: (seen.append((fork, k)), 0)[1])
    monkeypatch.setattr(oc_doorbell, "identify_caller", lambda label: (CALLER, None))
    monkeypatch.setattr(oc_seat, "start_manager_fork", lambda **k: pytest.fail("a re-arm forked"))
    monkeypatch.setattr(sys, "argv", ["oc_seat.py", "wait", flag, FORK, "--doorbell", doorbell, "--max", "60"])
    assert oc_seat.main() == 0
    assert seen == [(FORK, {"doorbell": doorbell, "max_s": 60, "caller": CALLER, "keep_others": False,
                            "force": False})]
    for argv, match in ((["wait", FORK, "--doorbell", doorbell], "belongs to a fork's bell"),
                        (["wait", flag, "not-a-session"], "--fork takes the fork's own id")):
        monkeypatch.setattr(sys, "argv", ["oc_seat.py", *argv])
        with pytest.raises(SystemExit, match=match):
            oc_seat.main()


@pytest.mark.parametrize("caller,extra,tail", [(None, [], 1500), (None, ["--tail", "20000"], 20000),
                                               (CALLER, [], 20000), (CALLER, ["--tail", "1500"], 1500)])
def test_wait_passes_its_tail_to_claude_only(world, monkeypatch, caller, extra, tail):
    """A Manager's re-armed wait prints the whole final message, as its first (fork) bell did; others keep 1500."""
    calls = []
    monkeypatch.setattr(oc_doorbell, "identify_caller", lambda label: (caller, None))
    monkeypatch.setattr(oc_claude, "wait", lambda sid, **kw: (calls.append((sid, kw["tail"])), 0)[1])
    monkeypatch.setattr(sys, "argv", ["oc_seat.py", "wait", FORK, *extra])
    assert oc_seat.main() == 0
    assert calls == [(FORK, tail)]


@pytest.mark.parametrize("code", [0, 4])
def test_a_stopped_quick_conductor_rings_with_its_programs_result_handle(world, monkeypatch, capsys, code):
    """The program bell's last line names quick_state's result (a later leg's, not the job), read from the root."""
    commit_report()
    row, st = conductor(21)
    add(world, (row, st))
    cid = row["execution_id"]
    world["notes"]["[ap:ROOT21]"] = quick_note("done" if code == 0 else "halted")
    assert run(world, monkeypatch, {FORK: 0, cid: code}, doorbell="program")[0] == code
    out = capsys.readouterr().out
    state = "done" if code == 0 else "halted"
    assert out.endswith(f"📌 result [ap:LEG2] · quick_state {state} · program [ap:ROOT21]\n")
    assert world["reads"] == ["[ap:ROOT21]"]


def test_the_result_line_is_a_courtesy_never_a_failure(world, monkeypatch, capsys):
    """An unreadable root, or a quick_state with no result yet: the ring keeps its code, with no line or 'no result'."""
    commit_report()
    row, st = conductor(22)
    add(world, (row, st))
    cid = row["execution_id"]
    assert run(world, monkeypatch, {FORK: 0, cid: 0}, doorbell="program")[0] == 0
    assert "📌" not in capsys.readouterr().out and world["reads"] == ["[ap:ROOT22]"]
    world["notes"]["[ap:ROOT22]"] = quick_note("halted", None)
    assert run(world, monkeypatch, {FORK: 0, cid: 4}, doorbell="program")[0] == 4
    assert "📌 no result yet · quick_state halted · program [ap:ROOT22]\n" in capsys.readouterr().out


def test_a_re_armed_wait_on_a_quick_conductor_names_its_result_and_no_one_else_reads(world, monkeypatch, capsys):
    """`oc_seat wait cc-‹Conductor›` (the forklift's re-arm) and an OpenCode Conductor add the line from their own
    records; a session that is not a quick Conductor reads nothing."""
    row, st = conductor(23)
    add(world, (row, st))
    cid = row["execution_id"]
    world["host"].states[cid].update(role="conductor", program=row["program"], labels=row["labels"])
    world["notes"]["[ap:ROOT23]"] = quick_note()
    monkeypatch.setattr(oc_doorbell, "identify_caller", lambda label: (CALLER, None))
    monkeypatch.setattr(oc_claude, "wait", lambda sid, **kw: 0)
    monkeypatch.setattr(oc_seat, "do_wait", lambda sid, max_s, **kw: 0)
    monkeypatch.setattr(oc_seat, "resolve_sid", lambda sid: sid)
    world["opencode"]["ses_sol3"] = {"metadata": {"kind": "conductor", "quick_program": True, "program": "[ap:ROOT23]"}}
    world["opencode"]["ses_seat"] = {"metadata": {"kind": "seat"}}
    for sid, line in ((cid, True), ("ses_sol3", True), (FORK, False), ("ses_seat", False)):
        world["reads"].clear()
        monkeypatch.setattr(sys, "argv", ["oc_seat.py", "wait", sid, "--max", "60"])
        assert oc_seat.main() == 0
        out = capsys.readouterr().out
        assert ("📌 result [ap:LEG2] · quick_state done · program [ap:ROOT23]" in out) is line
        assert world["reads"] == (["[ap:ROOT23]"] if line else [])


def test_wait_any_passes_an_explicit_tail_to_either_backend(world, monkeypatch):
    calls = []
    monkeypatch.setattr(oc_claude, "wait", lambda sid, **kw: (calls.append((sid, kw)), 0)[1])
    assert oc_seat.wait_any(FORK, 60) == 0
    assert oc_seat.wait_any(FORK, 60, tail=20000) == 0
    assert calls == [(FORK, {"max_s": 60, "superseded": None}),
                     (FORK, {"max_s": 60, "superseded": None, "tail": 20000})]
    monkeypatch.setattr(oc_seat, "do_wait", lambda sid, max_s, **kw: (calls.append((sid, kw)), 2)[1])
    assert oc_seat.wait_any("ses_sol", 60, tail=20000) == 2
    assert calls[-1] == ("ses_sol", {"superseded": None, "tail": 20000})


@pytest.mark.parametrize("doorbell,quick,phase1", [(None, True, 0), (None, False, 0), ("program", True, 0),
                                                 (None, True, 2), ("program", True, 5)])
def test_a_handover_during_either_lookup_is_seen_before_any_announcement_or_phase_two(
        world, monkeypatch, capsys, doorbell, quick, phase1):
    commit_report()
    row, st = conductor(21, quick=quick)
    add(world, (row, st))
    original = oc_seat.launched_conductors

    def lookup(fork):
        found = original(fork)
        world["registry"].handed.add(FORK)
        return found
    monkeypatch.setattr(oc_seat, "launched_conductors", lookup)
    code, waits = run(world, monkeypatch, {FORK: phase1, row["execution_id"]: 0}, doorbell=doorbell)
    assert code == 9 and [w[0] for w in waits.calls] == [FORK]
    assert world["registry"].log == [("arm", FORK), ("disarm", FORK)] and not world["registry"].armed
    out = capsys.readouterr().out
    assert "HANDED OVER" in out and "🚀" not in out and "ended" not in out and "already running" not in out


def test_phase_two_gets_only_the_budget_remaining_after_phase_one_and_lookup(world, monkeypatch):
    commit_report()
    row, st = conductor(22)
    add(world, (row, st))
    t, calls = [100.0], []
    original = oc_seat.launched_conductors

    def wait(sid, max_s, superseded=None, tail=None, result_text=None):
        calls.append((sid, max_s, tail))
        t[0] += 13
        if result_text is not None:
            result_text.append(ring_report(""))
        return 0

    def lookup(fork):
        t[0] += 7
        return original(fork)
    monkeypatch.setattr(oc_seat, "wait_any", wait)
    monkeypatch.setattr(oc_seat, "launched_conductors", lookup)
    assert oc_seat.fork_wait(FORK, doorbell="program", max_s=60, caller=CALLER, clock=lambda: t[0]) == 0
    assert [(sid, max_s) for sid, max_s, _ in calls] == [(FORK, 60), (row["execution_id"], 40)]


# ------------------------------------------------------------------ auto: the forklift's RING line, and claimed stops

def ring_report(line):
    """A forklift's final message (its receipt's report), its RING line last."""
    return ("[ap:RECEIPT]\nROUTE: PROCEED\nWorker: cc-worker · forklift of Manager-Session-219\n"
            "Programs:\n- created [ap:ROOT] · The quick program · Its Conductor started.\n"
            + line)


@pytest.mark.parametrize("record,choice,why", [
    ({"ring_mode": "now", "ring_reason": "Dan asked whether the option ever existed"},
     "now", "Dan asked whether the option ever existed"),
    ({"ring_mode": "at_end", "ring_reason": "a routine launch"}, "end", "a routine launch"),
    ({"ring_mode": "at_end", "ring_reason": "  routine  "}, "end", "routine"),
    ({"ring_mode": "at_end"}, "end", ""),
    ({"ring_reason": "no mode committed"}, "now", "no mode committed"),
    ({"ring_mode": None, "ring_reason": None}, "now", ""),
    ({}, "now", ""),
])
def test_the_committed_ring_mode_and_reason_are_read_exactly(record, choice, why):
    assert oc_seat.ring_choice(record) == (choice, why)


@pytest.mark.parametrize("record", [None, "", "RING: AT END · prose", [], ("at_end",)])
def test_ring_choice_refuses_anything_but_a_committed_mapping(record):
    with pytest.raises(TypeError):
        oc_seat.ring_choice(record)


def test_a_final_messages_ring_line_never_sets_the_choice():
    """The old prose regex is gone: a committed at_end is at_end however the displayed message reads."""
    assert oc_seat.ring_choice({"ring_mode": "at_end", "ring_reason": "routine"}) == ("end", "routine")
    assert not hasattr(oc_seat, "RING_LINE")


def test_auto_rings_at_the_launch_when_the_committed_mode_says_now(world, monkeypatch, capsys):
    commit_report(ring_mode="now", ring_reason="his answer")
    row, st = conductor(30)
    add(world, (row, st))
    cid = row["execution_id"]
    code, waits = run(world, monkeypatch, {FORK: 0, cid: 0}, final=ring_report("RING: AT END · prose ignored"))
    out = capsys.readouterr().out
    assert code == 0 and code.headline == f"🚜 forklift launched: [ap:ROOT30] · {cid}"
    assert [w[0] for w in waits.calls] == [FORK] and "🔔 its committed ring mode: NOW · his answer" in out
    assert f"oc_seat.sh wait {cid} --max 3000 --tail 20000`" in out                   # its program's own re-arm


def test_auto_at_end_with_no_inbox_rings_at_the_launch_exactly_as_today(world, monkeypatch, capsys):
    commit_report(ring_mode="at_end", ring_reason="a routine launch")
    row, st = conductor(31)
    add(world, (row, st))
    cid = row["execution_id"]
    code, waits = run(world, monkeypatch, {FORK: 0, cid: 0})
    out = capsys.readouterr().out
    assert code == 0 and code.headline == f"🚜 forklift launched: [ap:ROOT31] · {cid}" and [w[0] for w in waits.calls] == [FORK]
    assert "🔔 its committed ring mode: AT END · a routine launch" in out
    assert "(no inbox agent watches its program: this doorbell rings now, with its Conductor's re-arm)" in out
    assert f"oc_seat.sh wait {cid} --max 3000 --tail 20000`" in out                   # its program's own re-arm


def test_auto_with_a_full_program_rings_at_its_launch_whatever_the_mode_says(world, monkeypatch, capsys):
    commit_report(ring_mode="at_end", ring_reason="routine")
    full, st = conductor(32, quick=False)
    add(world, (full, st))
    code, waits = run(world, monkeypatch, {FORK: 0}, final=ring_report("RING: NOW · prose ignored"))
    out = capsys.readouterr().out
    assert code == 0 and len(waits.calls) == 1
    assert "a full program's doorbell rings at its launch only" in out and "committed ring mode" not in out


def keeper_up(ia, now=None):
    """The engine's keeper's last pass on the inbox's store: one heartbeat row (engine.seats.health.keeper reads it;
    without it a claim is refused and no watch is looked at)."""
    import os
    moment = time.time() if now is None else now
    with ia.seats().store.write("engine") as tx:
        tx.execute("INSERT INTO engine_heartbeat(id, pass, started_at, ended_at, pid) VALUES (1, 1, ?, ?, ?) "
                   "ON CONFLICT(id) DO UPDATE SET started_at=excluded.started_at, ended_at=excluded.ended_at",
                   (moment, moment, os.getpid()))


def covering_inbox(cid, program, monkeypatch=None, *, primary=(True, "")):
    """Inbox-001 covering, the engine's keeper alive, its watch on the quick Conductor `cid` (as its launch
    registered it); with `monkeypatch`, every piece of the receipt answers (claim_identity, the primary)."""
    import oc_inbox_agent as ia
    ia.start("[ap:INBX01]", launcher=lambda *a: "ses_inbox1", check_host=False)
    ia.beat("ses_inbox1")
    keeper_up(ia)
    assert ia.watch(cid, program=program, conductor=True, by="oc.sh quick",
                    alive=lambda s: (True, "alive"))["registered"]
    if monkeypatch is not None:
        monkeypatch.setattr(oc_seat, "claim_identity", lambda caller: (CALL, ""))
        monkeypatch.setattr(oc_seat, "manager_is_primary", lambda conversation: primary)
    return ia


CALL = {"runtime": "claude", "manager": CALLER.conversation, "task_id": "bforklift"}


def inbox_rings(ia, cid, kind="done"):
    """The keeper's Switchboard step ringing the watched Conductor's stop, as one pass does (the keeper is the one
    detector): the ring, then the row marked as that step's `_classify` marks it."""
    from engine.switchboard import watches as sb
    w = ia.load()["watches"][cid]
    found = {"kind": "quick", "state": kind, "result": "[ap:LEG2]", "question": "Which schema?" if kind == "halted"
             else None, "landed": "Result", "card": None, "why": []}
    ring_kind = "halt" if kind == "halted" else "result"
    got = ia.ring(w, {"kind": ring_kind, "cause": "manager", "facts": found, "reasons": []}, now=time.time(),
                  words=lambda target: (0, f"✅ {cid} idle · conductor\n{'-' * 96}\nDone: Result in [ap:LEG2].\n"))
    sb.update(ia.seats().store, w["id"], state="rang", last_item=got["n"], rang_at=time.time(),
              rings=int(w.get("rings") or 0) + 1, kind=ring_kind)
    return got["n"]


def receipt(verdict):
    return lambda call, **kw: {"verdict": verdict, "why": f"stand-in {verdict}",
                               "evidence": {"record": "user", "uuid": "u1"} if verdict == "received" else {}}


@pytest.mark.parametrize("doorbell", ["program", None])
@pytest.mark.parametrize("restated", [False, True])
def test_a_program_the_inbox_watches_rings_once_at_its_stop_settled_only_on_its_receipt(
        world, monkeypatch, capsys, tmp_path, doorbell, restated):
    row, st = conductor(21)
    add(world, (row, st))
    cid = row["execution_id"]
    ia = covering_inbox(cid, "[ap:ROOT21]", monkeypatch)
    real_claim, claim_receipts = ia.claim, []

    def claim_with_committed_receipt(*args, **kwargs):
        claim_receipts.append(kwargs.get("receipt"))
        return real_claim(*args, **kwargs)
    monkeypatch.setattr(ia, "claim", claim_with_committed_receipt)
    world["notes"]["[ap:ROOT21]"] = quick_note()
    final = None
    if doorbell is None:
        class ReportWrites:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                pass

            async def call(self, family, verb, params):
                if verb == "point.capture":
                    return '{"success": true, "detail": {"ap_id": "[ap:HUMAN1]"}}'
                assert (family, verb) == ("node", "append_note")
                return '{"success": true}'

        human_file, report_json = tmp_path / "human.md", tmp_path / "report.json"
        human_file.write_text("The quick program started.", encoding="utf-8")
        report_json.write_text(json.dumps({
            "fork_session": FORK, "manager_session_num": 219, "manager_session_id": MANAGER_ID,
            "fork_kind": "quick_fork", "route_kind": "done", "route_summary": "No overlap.",
            "ring_mode": "at_end", "ring_reason": "routine", "receipt_ap": "[ap:RECEIPT]",
            "programs": [{"program_ap": "[ap:ROOT21]", "disposition": "created",
                          "note": "a routine quick program; its worker; it needed an owner"}],
        }), encoding="utf-8")
        capsys.readouterr()
        with monkeypatch.context() as report_patch:
            report_patch.setattr(oc_seat, "WorkflowyHTTP", ReportWrites)
            report_patch.setattr(oc_seat, "launched_conductors", lambda fork: ([], None))
            assert oc_seat.cmd_report(SimpleNamespace(
                receipt="[ap:RECEIPT]", title="Routine launch", human_file=human_file, no_human=False,
                report_json=str(report_json), report_file=None, program_json=None, program_item=None)) == 0
        receipt_out = capsys.readouterr().out
        receipt_lines = receipt_out.splitlines()
        assert len(receipt_lines) == 2
        assert receipt_lines[0].startswith("✅ report appended → [ap:RECEIPT] · human → [ap:HUMAN1] · ")
        assert receipt_lines[1] == ("Final message: [ap:RECEIPT] on line 1, then your account with "
                                    "For the human → [ap:HUMAN1].")
        assert "ROUTE:" not in receipt_out
        final = "[ap:RECEIPT]\nThe quick program started. For the human → [ap:HUMAN1]"
    else:
        commit_report(ring_mode="at_end", ring_reason="routine", programs=[
            {"program_ap": "[ap:ROOT21]", "disposition": "created",
             "note": "a routine quick program; its worker; it needed an owner"}])

    if restated:
        final = ("[ap:RECEIPT]\n\nThe independent audit is running; its answer arrives at the program stop.\n\n"
                 "Programs:\n- created [ap:ROOT21] · The independent audit · Its Conductor started.\n\n"
                 "RING: AT END · routine launch")
        assert "Worker:" not in final and "ROUTE:" not in final

    rung = []
    code, waits = run(world, monkeypatch, {FORK: 0, cid: 0}, doorbell=doorbell, final=final,
                      sleep=lambda s: rung or rung.append(inbox_rings(ia, cid)))
    out = capsys.readouterr().out
    assert code == 0 and code.headline.startswith("🚜 forklift launched: [ap:ROOT21] · ")
    assert "its program stopped (📥1): [ap:ROOT21] finished, Result ready: [ap:LEG2]" in code.headline
    assert [(w[0], w[1]) for w in waits.calls] == [(FORK, 3000), (cid, 0)]   # then its closing words, read once
    assert world["registry"].log == [("arm", FORK), ("disarm", FORK)]      # the Bell stays on the fork's target
    assert "this doorbell has claimed its stop" in out and "only once this call's own notice is in your conversation" in out
    assert "arm no doorbell of your own" not in out and "🏁 its program stopped (📥1)" in out
    assert "📌 result [ap:LEG2] · quick_state done · program [ap:ROOT21]\n🏁 its program stopped (📥1)" in out
    assert out.endswith("🏁 its program stopped (📥1): [ap:ROOT21] finished, Result ready: [ap:LEG2]\n")
    assert claim_receipts == ["[ap:RECEIPT]"]            # the committed receipt, never a scrape of the final prose
    item = ia.load()["items"]["1"]
    assert item["state"] == "delivering" and item["delivery"]["call"] == CALL and "printed_at" not in item["delivery"]
    assert ia.waiting(ia.load()) == [] and not ia.load()["watches"][cid].get("claim")
    assert ia.settle_claims(receipt=receipt("received"), alive=lambda e: False)["returned"] == [1]   # not printed
    assert ia.load()["items"]["1"]["state"] == "held"


def test_the_report_is_marked_printed_only_after_the_whole_notice_is_written_then_its_receipt_settles_it(
        world, monkeypatch, capsys):
    commit_report(ring_mode="at_end", ring_reason="routine")
    row, st = conductor(22)
    add(world, (row, st))
    cid = row["execution_id"]
    ia = covering_inbox(cid, "[ap:ROOT22]", monkeypatch)
    world["notes"]["[ap:ROOT22]"] = quick_note()
    rung, seen = [], []
    monkeypatch.setattr(oc_seat, "wait_any", Waits({FORK: 0, cid: 0}, world["registry"], final=None))

    def call():
        return oc_seat.fork_wait(FORK, doorbell="program", max_s=3000, caller=CALLER,
                                     sleep=lambda s: rung or rung.append(inbox_rings(ia, cid)))
    real = ia.delivered_printed
    monkeypatch.setattr(ia, "delivered_printed", lambda n: seen.append(capsys.readouterr().out) or real(n))
    capsys.readouterr()                                  # the inbox's own start lines, before this notice
    assert oc_doorbell.manager_notice(call, manager=True, target="X") == 0
    assert len(seen) == 1 and seen[0].startswith("🚜 forklift launched: [ap:ROOT22]")
    assert "📌 result [ap:LEG2] · quick_state done · program [ap:ROOT22]" in seen[0]   # all of it, before the mark
    assert ia.load()["items"]["1"]["delivery"]["printed_at"]
    assert ia.settle_claims(receipt=receipt("pending"), alive=lambda e: False)["waiting"] == [1]
    assert ia.settle_claims(receipt=receipt("received"), alive=lambda e: False)["settled"] == [1]
    item = ia.load()["items"]["1"]
    assert (item["state"], item["delivered_by"], item["receipt"]["uuid"]) == ("done", FORK, "u1")
    assert [e["event"] for e in ia.read_log()].count("delivered") == 1


def test_an_exception_after_taking_the_stop_never_marks_it_printed(monkeypatch, capsys):
    marked = []

    def boom():
        print("🏁 its program stopped (📥1): …")
        raise RuntimeError("killed mid-notice")
    with pytest.raises(RuntimeError):
        oc_doorbell.manager_notice(boom, manager=True, target="X")
    code = oc_doorbell.Outcome(0, "x", after=lambda: marked.append(1))
    assert oc_doorbell.manager_notice(lambda: code, manager=False, target="X") == 0 and marked == [1]
    assert "🏁 its program stopped" in capsys.readouterr().out


def test_auto_now_leaves_the_program_with_the_inbox(world, monkeypatch, capsys):
    commit_report(ring_mode="now", ring_reason="a question for Dan")
    row, st = conductor(23)
    add(world, (row, st))
    cid = row["execution_id"]
    ia = covering_inbox(cid, "[ap:ROOT23]", monkeypatch)
    code, waits = run(world, monkeypatch, {FORK: 0, cid: 0}, final=ring_report("RING: NOW · a question for Dan"))
    out = capsys.readouterr().out
    assert code == 0 and [w[0] for w in waits.calls] == [FORK]
    assert f"📥 The engine already watches [ap:ROOT23] (Conductor {cid})" in out and "🛎️" not in out
    assert not ia.load()["watches"][cid].get("claim")


@pytest.mark.parametrize("why", ["it is not a background task of this Manager (its output is not the Manager's task file)",
                                 "this Manager is no longer the current primary (Manager-Session-220 is)"])
def test_auto_at_end_rings_now_exactly_as_today_when_any_piece_of_the_receipt_is_missing(
        world, monkeypatch, capsys, why):
    commit_report(ring_mode="at_end", ring_reason="routine")
    row, st = conductor(24)
    add(world, (row, st))
    cid = row["execution_id"]
    ia = covering_inbox(cid, "[ap:ROOT24]")
    monkeypatch.setattr(oc_seat, "claim_identity", lambda caller: (None, why))
    code, waits = run(world, monkeypatch, {FORK: 0, cid: 0}, final=ring_report("RING: AT END · routine"))
    out = capsys.readouterr().out
    assert code == 0 and "the inbox agent watches its program" in code.headline and len(waits.calls) == 1
    assert f"(this doorbell rings now: {why}; the inbox's batch carries its program's stop)" in out
    assert not ia.load()["watches"][cid].get("claim")


@pytest.mark.parametrize("how, doorbell", [("unreadable", "program"), ("refused", None), ("refused", "program")],
                         ids=["unreadable", "refused-auto", "refused-program"])
def test_a_claim_that_cannot_be_made_claims_nothing_and_a_refused_one_takes_the_no_inbox_path(
        world, monkeypatch, capsys, how, doorbell):
    """A claim the inbox cannot write (an unreadable record) leaves the engine's watch in place: the doorbell rings
    now and the batch carries the stop. A claim refused because nothing watches the program any more (here its watch
    closed between the doorbell's look and its claim) takes the no-inbox path, never "the inbox agent watches its
    program": auto rings now with its headline and the Conductor's re-arm; an explicit program doorbell waits on the
    Conductor itself. No claim is left on any row."""
    commit_report(ring_mode="at_end", ring_reason="routine")
    row, st = conductor(25)
    add(world, (row, st))
    cid = row["execution_id"]
    ia = covering_inbox(cid, "[ap:ROOT25]", monkeypatch)
    real = ia.claim

    def unreadable(*_a, **_k):
        raise RuntimeError("the inbox record is unreadable")

    def closed_first(*a, **k):
        ia.unwatch(cid)
        return real(*a, **k)
    monkeypatch.setattr(ia, "claim", unreadable if how == "unreadable" else closed_first)
    code, waits = run(world, monkeypatch, {FORK: 0, cid: 0}, doorbell=doorbell,
                      final=ring_report("RING: AT END · routine"))
    out = capsys.readouterr().out
    why = "the inbox record is unreadable" if how == "unreadable" else "the engine keeps no watch on it"
    assert code == 0 and f"(its stop could not be claimed from the inbox: {why})" in out
    from engine.switchboard import watches as sb
    assert not any(w.get("claim") for w in sb.live(ia.seats().store))
    if how == "unreadable":                                            # its watch keeps the stop
        assert "the inbox agent watches its program" in code.headline and ia.watching(cid)
        assert len(waits.calls) == 1                                   # rang at the launch: no wait on its Conductor
        return
    assert "the inbox agent watches its program" not in getattr(code, "headline", "") and not ia.watching(cid)
    if doorbell is None:                                               # auto: the no-inbox headline and the re-arm
        assert "(no inbox agent watches its program: this doorbell rings now, with its Conductor's re-arm)" in out
        assert f"oc_seat.sh wait {cid} --max 3000 --tail 20000`" in out
        assert code.headline == f"🚜 forklift launched: [ap:ROOT25] · {cid}" and len(waits.calls) == 1
    else:                                                              # program: it waits on the Conductor itself
        assert f"🔔 this doorbell now waits on its quick program's Conductor {cid}" in out
        assert [w[0] for w in waits.calls] == [FORK, cid]


def test_at_max_the_claim_is_let_go_and_the_batch_carries_the_stop(world, monkeypatch, capsys):
    commit_report(ring_mode="at_end", ring_reason="routine")
    row, st = conductor(26)
    add(world, (row, st))
    cid = row["execution_id"]
    ia = covering_inbox(cid, "[ap:ROOT26]", monkeypatch)
    t = [0.0]
    code, _ = run(world, monkeypatch, {FORK: 0, cid: 0}, doorbell="program", max_s=12,
                  sleep=lambda s: t.__setitem__(0, t[0] + s), clock=lambda: t[0])
    assert code == 2 and "arm nothing" in code.headline and t[0] == 12
    assert not ia.load()["watches"][cid].get("claim")
    n = inbox_rings(ia, cid)                                       # its stop, after the call: the batch's
    assert [i["n"] for i in ia.waiting(ia.load())] == [n]


def test_a_handover_lets_go_of_a_claimed_stop_and_the_batch_carries_it(world, monkeypatch, capsys):
    commit_report(ring_mode="at_end", ring_reason="routine")
    row, st = conductor(27)
    add(world, (row, st))
    cid = row["execution_id"]
    ia = covering_inbox(cid, "[ap:ROOT27]", monkeypatch)

    def sleep(_s):                       # the stop rings, then a newer Manager re-arms this forklift's doorbell
        inbox_rings(ia, cid)
        world["registry"].handed.add(FORK)
    code, _ = run(world, monkeypatch, {FORK: 0, cid: 0}, doorbell="program", sleep=sleep)
    assert code == oc_backend.EXIT_HANDED_OVER and "HANDED OVER" in capsys.readouterr().out
    assert not hasattr(oc_seat, "_wake_inbox_tick")   # nothing to arm: the engine's keeper advances the batch
    assert [i["n"] for i in ia.waiting(ia.load())] == [1]


def test_a_manager_no_longer_the_primary_lets_its_stop_go_to_the_batch(world, monkeypatch, capsys):
    commit_report(ring_mode="at_end", ring_reason="routine")
    row, st = conductor(28)
    add(world, (row, st))
    cid = row["execution_id"]
    ia = covering_inbox(cid, "[ap:ROOT28]", monkeypatch,
                        primary=(False, "this Manager is no longer the current primary (Manager-Session-220 is)"))
    rung = []
    code, _ = run(world, monkeypatch, {FORK: 0, cid: 0}, doorbell="program",
                  sleep=lambda s: rung or rung.append(inbox_rings(ia, cid)))
    out = capsys.readouterr().out
    assert code == 0 and "its stop goes to the current primary in the inbox's batch" in code.headline
    assert "but this Manager is no longer the current primary (Manager-Session-220 is)" in out
    assert ia.load()["items"]["1"]["state"] == "held" and [i["n"] for i in ia.waiting(ia.load())] == [1]


def test_a_newer_claim_takes_the_stop_and_the_older_doorbell_stops(world, monkeypatch, capsys):
    import os
    commit_report(ring_mode="at_end", ring_reason="routine")
    row, st = conductor(29)
    add(world, (row, st))
    cid = row["execution_id"]
    ia = covering_inbox(cid, "[ap:ROOT29]", monkeypatch)
    code, _ = run(world, monkeypatch, {FORK: 0, cid: 0}, doorbell="program",
                  sleep=lambda s: ia.claim(cid, fork="cc-newer", call=CALL, pid=os.getppid()))
    assert code == oc_backend.EXIT_HANDED_OVER
    assert "another doorbell has claimed [ap:ROOT29]'s stop" in capsys.readouterr().out
    assert ia.load()["watches"][cid]["claim"]["fork"] == "cc-newer"


def test_a_halt_stays_the_inbox_s_while_the_claimant_waits_for_the_end(world, monkeypatch, capsys):
    commit_report(ring_mode="at_end", ring_reason="routine")
    row, st = conductor(34)
    add(world, (row, st))
    cid = row["execution_id"]
    ia = covering_inbox(cid, "[ap:ROOT34]", monkeypatch)
    t = [0.0]

    def sleep(s):
        if t[0] == 0:
            inbox_rings(ia, cid, kind="halted")
        t[0] += s
    code, _ = run(world, monkeypatch, {FORK: 0, cid: 0}, doorbell="program", max_s=10, sleep=sleep,
                  clock=lambda: t[0])
    assert code == 2                                                 # still waiting for its end at --max
    state = ia.load()
    (item,) = state["items"].values()
    assert item["state"] == "held" and "claim" not in item and ia.waiting(state) == [item]   # the halt bar's


@pytest.mark.parametrize("change", ["the inbox stands down", "the keeper stops"])
def test_at_max_only_a_silent_keeper_makes_the_call_name_the_conductors_re_arm(world, monkeypatch, capsys, change):
    """The watch is the engine's, not the inbox's: an inbox standing down leaves the stop to the engine (it then goes
    to the primary at once), so the call arms nothing; only a keeper that stopped passing leaves it unheard."""
    commit_report(ring_mode="at_end", ring_reason="routine")
    row, st = conductor(35)
    add(world, (row, st))
    cid = row["execution_id"]
    ia = covering_inbox(cid, "[ap:ROOT35]", monkeypatch)
    t = [0.0]

    def sleep(s):
        if t[0] == 0:
            if change == "the inbox stands down":
                ia.stop("ses_inbox1")                  # no successor: the Manager on duty is the primary now
            else:
                keeper_up(ia, now=time.time() - 3600)  # nothing looks at the watch any more
        t[0] += s
    code, _ = run(world, monkeypatch, {FORK: 0, cid: 0}, doorbell="program", max_s=6, sleep=sleep, clock=lambda: t[0])
    out = capsys.readouterr().out
    assert code == 2
    if change == "the inbox stands down":
        assert "arm nothing" in code.headline and "re-arm on its Conductor" not in out
        assert ia.watching(cid) and not ia.load()["watches"][cid].get("claim")
    else:
        assert "no inbox covers its stop now: re-arm on its Conductor" in code.headline
        assert f"oc_seat.sh wait {cid} --max 3000 --tail 20000`" in out and "arm nothing" not in out


def test_a_stop_it_cannot_take_is_left_to_the_inbox_never_retried_in_a_loop(world, monkeypatch, capsys):
    commit_report(ring_mode="at_end", ring_reason="routine")
    row, st = conductor(33)
    add(world, (row, st))
    cid = row["execution_id"]
    ia = covering_inbox(cid, "[ap:ROOT33]", monkeypatch)
    refused = []
    monkeypatch.setattr(ia, "begin_delivery", lambda *a, **k: refused.append(a) and None)
    rung = []
    code, _ = run(world, monkeypatch, {FORK: 0, cid: 0}, doorbell="program",
                  sleep=lambda s: rung or rung.append(inbox_rings(ia, cid)))
    assert code == 0 and "its stop is the inbox's" in code.headline and len(refused) == 1
    assert "its stop is already the engine's (📥1, claimed)" in capsys.readouterr().out
    assert [i["n"] for i in ia.waiting(ia.load())] == [1]   # released: the batch carries it


def test_the_older_names_are_the_one_bell():
    assert oc_seat.forklift_wait is oc_seat.fork_wait and oc_seat.forklift_flag is oc_seat.fork_flag
    assert not hasattr(oc_seat, "fork_doorbell")
    assert (oc_seat.FORKLIFT_DOORBELLS, oc_seat.DEFAULT_FORKLIFT_DOORBELL) == (oc_seat.FORK_DOORBELLS, "auto")
