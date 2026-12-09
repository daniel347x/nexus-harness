"""A Conductor forks itself on Claude Code, offline: `oc_seat fork --self` (contract [ap:CCKOJZ] §9.2-§9.6 with the
LOCK's and the pre-pass's rulings R1-R12): the call proof by --return/--note words, room, in-lock one-call-one-fork,
the §9.4 labels and title (R5, R9), its Conductor context target (R6), §9.6's first message for a full and a quick
program (R7, R12), the beside line, every refusal with Nothing started (OpenCode released with U3 P2's doors: the
dark refusal is proven behind a flipped-back flag, R3), the seat cap left out
(R2), its bell and account, `wait --fork` and `forks`. Fakes only: no host, Workflowy, stdin or network."""
import io
import re
import sys
import time
import uuid
from contextlib import nullcontext, redirect_stdout
from pathlib import Path
from types import SimpleNamespace

import pytest

import oc_backend
import oc_claude
import oc_common
import oc_doorbell
import oc_managers
import oc_seat
from claude_headless.host import validate_labels
from test_oc_seat_manager_fork import NOW, Clock, NoStdin, answer, bash, entry, write

REAL_START = oc_claude.start
CON = "cc-" + str(uuid.UUID(int=7))
FORK = "cc-" + str(uuid.UUID(int=8))
RET, RET2 = "[ap:RET001]", "[ap:RET002]"
PROGRAM = "[ap:PROGRM]"

# §9.6 exactly as the specification writes it (its block, wrapped), placeholders and all: the script sends this text.
SPEC_9_6 = """
You are a CONDUCTOR FORK (session ‹fork id›) of ‹base id›, Conductor -NNN of [ap:PROG], copied just after
the call that started you. Everything above is that Conductor's conversation, and you hold it as your own:
its Toolkit reading, its program, its accounts of earlier returns and everything said to it. You are the
Conductor for one piece of work, and then you end.

The work: handle what the call above named. Returns: ‹[ap:…], …›. Note: ‹the note, or none›. Do what
📥 When a worker returns [ap:IFLO88] says, all of it, exactly as you would in your own turn and with the
authority you hold: read what came back, rule and record what the DECISION block requires, persist Ledger
items, write the next socket (its dispatch, a prompt author's socket with its prompt_for, or the prompt
itself), and update ConductorState and the card's progress line.

Three things differ from your own turn.
1. Your copy of ConductorState is as old as the base's last read of it. Read the page as it stands before
   you rely on it or edit it, and edit it by targeted edits, never by replacing the note. Read again, by
   need, any page an account above says has changed since.
2. You start nothing that outlives you and wait on nothing but your own short legwork: no oc_seat.sh
   dispatch, fork, quick or resume, no relay start or resume, no map refresh, no registry, no self-resume,
   no steer, no question to the Manager. Write the in_flight row of every seat that must start (status:
   starting) and a next_step that holds the commands; the base runs them. A helper or a quick check you
   need in order to decide is yours to start and collect in the foreground (--parent-seat ‹fork id›).
3. You end with your account to the base, as your last message, and then you stop. The call above took
   effect and you are its result: never run it, or any fork --self, again. Anything in the conversation
   after that call is the base's, not yours.

Your account, written as you would end a turn: what came back and what it means · Decided (each ruling,
with its DECISION) · Wrote (every page you created or changed, by handle) · Still running, and what to
expect · For the Manager or Dan (a question with your recommendation, or none) · Doubts (or none) · Read
again and again (a Toolkit page later returns will need too, or none) · Run now: a fenced block, one exact
command per line, in order, each with what it starts and whose in_flight row takes its id; then "Then:"
what follows each return. It says nothing the pages do not hold.
"""


def unwrap(block: str) -> str:
    """The block's wrapped lines joined: a blank line keeps a paragraph, a numbered item starts its own line."""
    lines: list[str] = []
    for raw in block.strip("\n").splitlines():
        line = raw.strip()
        if not line:
            lines.append("")
        elif not lines or lines[-1] == "" or re.match(r"\d\. ", line):
            lines.append(line)
        else:
            lines[-1] += " " + line
    return "\n".join(lines)


def spec_text(fid: str, *, returns: str, note: str = "none") -> str:
    return (unwrap(SPEC_9_6).replace("‹fork id›", fid).replace("‹base id›", CON).replace("-NNN", "-007")
            .replace("[ap:PROG]", PROGRAM).replace("‹[ap:…], …›", returns).replace("‹the note, or none›", note))


def conductor_call(*returns, note=None, background=True, tid="toolu_c1", prefix="bash /mnt/e/x/oc_seat.sh fork --self"):
    command = prefix + "".join(f' --return "{r}"' for r in returns) + (f' --note "{note}"' if note is not None else "")
    return [entry("user", "a worker returned"),
            entry("assistant", [{"type": "tool_use", "id": "t0", "name": "Read", "input": {}}], mid="msg_1"),
            entry("user", [answer("t0")]),
            entry("assistant", [bash(command, tid, background=background)], mid="msg_2", uid="call-entry-1")]


class Host:
    """The Conductor's own host record, its live forks (list rows) and its context reading."""
    def __init__(self, record, *, health=None, ctx=None, rows=()):
        self.health = {"seat_fork": 1, "manager_fork": 1, "conductor_fork": 1} if health is None else health
        self.record, self.rows, self.states = record, list(rows), {}
        self.ctx = {"ok": True, "fraction_used": 0.30, "window_tokens": 1_000_000} if ctx is None else ctx
        self.socket_path = Path("/nonexistent/host.sock")

    def call(self, method, **params):
        params.pop("wait", None)
        if method == "state":
            eid = params["execution_id"]
            return self.record if eid == CON else self.states.get(eid, {})
        if method == "list":
            return self.rows
        if method == "get_context_usage":
            return self.ctx
        raise AssertionError(method)


def _wire_holder_evidence(monkeypatch, state, program):
    """Wire changing registry fixtures through real Store, Meta and Room, never a holder replacement."""
    import oc_meta
    from engine.meta import Meta
    from engine.meta.feeds import MemoryClaude, MemoryOpenCode, MemoryRecords
    from engine.seats import Seats
    from fixtures.w1_fixtures import T0, make_card1, make_meta_store

    class Records(MemoryRecords):
        def root(self, handle):
            state["registry"].append(handle)
            return super().root(handle)

    def open_meta(**kwargs):
        bound = state["bound"]
        if isinstance(bound, Exception):
            raise bound
        sid, number = bound if bound else (None, None)
        # The legacy field retains this test's deliberately short cc-another identity as authored evidence.
        rows = [{"number": number, "opencode_session_id": sid}] if sid else []
        records, cc, oc = Records(), MemoryClaude(), MemoryOpenCode()
        records.roots[program] = {"name": f"{program} Fixture program #prog-root", "note": "",
                                  "registry": rows, "children": []}
        cards = []
        if sid:
            labels = {"kind": "conductor", "program": program, "registry_n": number, "conductor_n": number}
            cards = [make_card1(sid, program=program, lifetime_class="conductor", labels=labels)]
            if sid.startswith("cc-"):
                cc.put({"id": sid, "role": "conductor", "program": program, "owner": "host",
                        "state": "ready", "labels": labels, "created": T0, "recency": T0})
            else:
                oc.write({"id": sid, "metadata": labels, "time": {"created": T0 * 1000}})
        store = make_meta_store(sessions=cards)
        return Meta(store, Seats(store), feeds={"records": records, "claude": cc, "opencode": oc}, clock=lambda: T0)

    monkeypatch.setattr(oc_meta, "open_meta", open_meta)


@pytest.fixture
def conducting(tmp_path, monkeypatch):
    record = {"execution_id": CON, "role": "conductor", "cwd": str(tmp_path), "generation": 4, "program": PROGRAM,
              "requested_model": "claude-opus-5-5", "requested_effort": "xhigh",
              "labels": {"kind": "conductor", "registry_n": 7, "program_core": "PROGRM", "quick_program": True,
                         "title": f"{PROGRAM}-007 · the program"},
              "native_transcript_path_expected": write(tmp_path / "c.jsonl", conductor_call(RET))}
    state = {"host": Host(record), "started": [], "quick": False, "bound": (CON, 7), "registry": []}
    monkeypatch.setattr(oc_claude, "connect", lambda *a, **k: state["host"])
    monkeypatch.setattr(oc_seat.time, "time", lambda: NOW)
    monkeypatch.setattr(sys, "stdin", NoStdin())
    monkeypatch.setattr(oc_seat, "stamp_sender", lambda: (CON, "conductor"))

    _wire_holder_evidence(monkeypatch, state, PROGRAM)
    monkeypatch.setattr(oc_seat, "root_is_quick", lambda program: state["quick"])

    def forbidden(*a, **k):
        pytest.fail("a Conductor's door wrote Workflowy, used a socket, a fork packet or a result AP")
    for name in ("Workflowy", "guard_socket", "fork_receipt", "SocketRunNumber"):
        monkeypatch.setattr(oc_seat, name, forbidden)
    monkeypatch.setattr(oc_seat.oc_fork_packet, "begin", forbidden)
    monkeypatch.setattr(oc_seat.oc_fork_packet, "gather", forbidden)

    def start(**kw):
        kw["precheck"](kw["host"])
        if callable(kw["prompt"]):          # oc_claude.start composes a callable first message after its lock
            kw["prompt"] = kw["prompt"]()
        state["started"].append(kw)
        kw["on_id"](kw["execution_id"], {})
        return {"message_uuid": "abcdef0123", "acknowledged": True}
    monkeypatch.setattr(oc_claude, "start", start)
    state["env"] = {"CC_CONTEXT_EXECUTION_ID": CON, "CC_CONTEXT_BINDING": "the-binding",
                    "CC_CONTEXT_HOST_SOCKET": "/nonexistent/host.sock"}
    for key, value in state["env"].items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("OPENCODE_SESSION_ID", raising=False)
    return state


def fork(state, *returns, note=None, background=True, **kw):
    """Write the Conductor's one call into its transcript, then run the door's start for it."""
    write(Path(state["host"].record["native_transcript_path_expected"]),
          conductor_call(*returns, note=note, background=background))
    return oc_seat.start_conductor_fork(returns=list(returns), note=note, environ=state["env"], **kw)


def fast_proof(monkeypatch):
    real, clock = oc_seat.manager_fork_call, Clock()
    monkeypatch.setattr(oc_seat, "manager_fork_call", lambda *a, **k: real(*a, **{
        **k, "budget": 0.5, "clock": clock, "sleep": clock.sleep}))


# ------------------------------------------------------------------------------------ the fork: identity (§9.4)

def test_the_door_forks_a_worker_with_section_9_4s_labels_title_and_its_bases_conductor_target(conducting, capsys):
    started = fork(conducting, RET, RET2)
    kw = conducting["started"][-1]
    assert started == (kw["execution_id"], "toolu_c1", True)
    assert (kw["role"], kw["fork_from"], kw["fork_self_binding"], kw["socket"], kw["system_prompt"]) == (
        "worker", CON, "the-binding", None, None)
    assert (kw["cwd"], kw["program"], kw["model"], kw["effort"]) == (
        conducting["host"].record["cwd"], PROGRAM, "claude-opus-5-5", "xhigh")
    assert kw.get("agent") is None and kw.get("parent") is None and "login" not in kw
    # R6: the Conductor profile's own target, 0.70 for Claude Opus, stamped at start.
    assert kw["context_target"] == 0.70 == oc_common.profile_target(
        oc_common.context_profile("claude-opus-5-5"), 1_000_000, role="conductor")
    labels = kw["labels"]
    assert {k: labels[k] for k in ("kind", "fork_source", "forked_from", "fork_point", "fork_call", "program",
                                   "program_core", "conductor_n", "conductor_id", "returns", "variant",
                                   "model_ref")} == {
        "kind": "fork", "fork_source": "conductor", "forked_from": CON, "fork_point": "call", "fork_call": "toolu_c1",
        "program": PROGRAM, "program_core": "PROGRM", "conductor_n": 7, "conductor_id": CON,
        "returns": f"{RET} {RET2}", "variant": "xhigh", "model_ref": "anthropic/claude-opus-5-5#xhigh"}
    assert type(labels["conductor_n"]) is int                                     # the app tests the type (U3)
    assert labels["title"] == f"{PROGRAM}-007 ▸ 🍴 Conductor fork · {RET}, {RET2}"
    for absent in ("socket", "quick", "registry_n", "manager_session", "result", "fork_packet", "seat_base"):
        assert absent not in labels, absent
    stamp = {k: labels.get(k) for k in ("stamp_v", "row", "row_by", "leg", "launcher", "program", "socket")}
    assert stamp == {"stamp_v": 1, "row": "CONDUCTOR.fork", "row_by": "default", "leg": 1,
                     "launcher": "oc_seat.fork_self_conductor", "program": PROGRAM, "socket": None}
    assert validate_labels(labels) == labels and len(labels) <= 32              # scalars only (R9), within the cap
    assert oc_seat.helper_row(labels) == "HELPER.Conductor"                     # its helpers: the Conductor's
    who = oc_managers.identity_of({"conversation": started.eid, "backend": "claude", "manager": False, "numbers": []},
                                  {"role": "worker", "program": PROGRAM, "labels": labels})
    assert (who["kind"], who["fork"], who["stamp"]) == ("session", False, None)  # R10: never a Manager's fork
    assert kw["prompt"] == oc_seat.conductor_fork_prompt(sid=started.eid, base=CON, n=7, program=PROGRAM,
                                                         returns=[RET, RET2], note=None, quick=False)
    out = capsys.readouterr().out
    assert (f"🍴 CONDUCTOR FORK {started.eid} · fork of {CON} (Conductor -007 of {PROGRAM}) · "
            f"anthropic/claude-opus-5-5#xhigh · returns: {RET}, {RET2}\n") in out
    assert "beside" not in out and "the-binding" not in out and "first message abcdef01 · acknowledged" in out
    assert conducting["registry"] == [PROGRAM]                                  # proved its program's live Conductor


def test_a_stamped_base_target_is_the_forks_and_a_level_change_keeps_the_model(conducting):
    conducting["host"].record["context_target"] = 0.6
    fork(conducting, RET, variant="max")
    kw = conducting["started"][-1]
    assert kw["context_target"] == 0.6 and (kw["model"], kw["effort"]) == ("claude-opus-5-5", "max")
    assert kw["labels"]["model_ref"] == "anthropic/claude-opus-5-5#max"


def test_a_note_only_fork_and_a_fork_with_returns_and_a_note(conducting, capsys):
    """R5 with R9: a --note-only fork is titled `· note`, labelled returns "" and announced `returns: none · note`;
    with returns and a note the title lists the returns only."""
    alone = fork(conducting, note="the Manager asks whether U2 may start")
    labels = conducting["started"][-1]["labels"]
    assert (labels["title"], labels["returns"]) == (f"{PROGRAM}-007 ▸ 🍴 Conductor fork · note", "")
    assert f"🍴 CONDUCTOR FORK {alone.eid} · fork of {CON} (Conductor -007 of {PROGRAM}) · " \
           "anthropic/claude-opus-5-5#xhigh · returns: none · note\n" in capsys.readouterr().out
    assert "Returns: none. Note: the Manager asks whether U2 may start. Do what" in conducting["started"][-1]["prompt"]
    both = fork(conducting, RET, note="fork cc-dead died on this return")
    labels = conducting["started"][-1]["labels"]
    assert (labels["title"], labels["returns"]) == (f"{PROGRAM}-007 ▸ 🍴 Conductor fork · {RET}", RET)
    assert f"{both.eid} · fork of {CON} (Conductor -007 of {PROGRAM}) · anthropic/claude-opus-5-5#xhigh · " \
           f"returns: {RET} · note\n" in capsys.readouterr().out


# ------------------------------------------------------------------------------------ the first message (§9.6)

def test_the_first_message_is_section_9_6_as_written_for_a_full_program():
    text = oc_seat.conductor_fork_prompt(sid=FORK, base=CON, n=7, program=PROGRAM, returns=[RET, RET2], note=None,
                                         quick=False)
    assert text == spec_text(FORK, returns=f"{RET}, {RET2}")
    assert text == oc_seat.conductor_fork_prompt(sid=FORK, base=CON, n=7, program=PROGRAM, returns=[RET, RET2],
                                                 note=None, quick=False, runtime="opencode")   # R12: one symbol
    with pytest.raises(ValueError, match="claude, opencode or antigravity"):   # the released runtimes
        oc_seat.conductor_fork_prompt(sid=FORK, base=CON, n=7, program=PROGRAM, returns=[RET], note=None, quick=False,
                                      runtime="codex")
    noted = oc_seat.conductor_fork_prompt(sid=FORK, base=CON, n=7, program=PROGRAM, returns=[], note="a steer",
                                          quick=False)
    assert noted == spec_text(FORK, returns="none", note="a steer")


def test_the_quick_variant_names_quick_program_and_quick_state_and_the_beside_line_closes_it():
    """R7: a quick program's second paragraph names ⚡ QUICK PROGRAM [ap:XUWU84], *For the Conductor* step 5 and *The
    next worker*, and ConductorState reads `quick_state`, everywhere; nothing else changes."""
    full = spec_text(FORK, returns=RET)
    quick = oc_seat.conductor_fork_prompt(sid=FORK, base=CON, n=7, program=PROGRAM, returns=[RET], note=None,
                                          quick=True)
    assert quick == full.replace(
        "📥 When a worker returns [ap:IFLO88] says",
        "⚡ QUICK PROGRAM [ap:XUWU84] says (*For the Conductor* step 5 and *The next worker*)").replace(
        "ConductorState", "`quick_state`")
    assert "ConductorState" not in quick and quick.count("`quick_state`") == 2
    beside = oc_seat.conductor_fork_prompt(sid=FORK, base=CON, n=7, program=PROGRAM, returns=[RET], note=None,
                                           quick=False, beside=["cc-a is handling [ap:X] since 09:10Z",
                                                                "cc-b is handling a note since 09:12Z"])
    assert beside == full + ("\nBeside you: cc-a is handling [ap:X] since 09:10Z; cc-b is handling a note since "
                             "09:12Z. Read ConductorState again just before each edit.")


def test_the_variant_follows_the_roots_policy_profile_never_the_quick_program_label(conducting, monkeypatch):
    fork(conducting, RET)                                       # label quick_program True, root no longer quick
    assert "📥 When a worker returns [ap:IFLO88]" in conducting["started"][-1]["prompt"]
    conducting["quick"] = True
    fork(conducting, RET)
    assert "⚡ QUICK PROGRAM [ap:XUWU84]" in conducting["started"][-1]["prompt"]

    class Root:
        note = ""

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            pass

        async def read_note(self, handle):
            assert handle == PROGRAM
            return "name", Root.note
    monkeypatch.undo()                                          # the real root_is_quick, a fake Workflowy
    monkeypatch.setattr(oc_seat, "Workflowy", Root)
    Root.note = "Program root\n```yaml\npolicy:\n  profile: quick\nquick_state:\n  state: running\n```\n"
    assert oc_seat.root_is_quick(PROGRAM) is True
    Root.note = "Program root\n```yaml\npolicy:\n  profile: full\n```\n"
    assert oc_seat.root_is_quick(PROGRAM) is False


# ------------------------------------------------------------------------------------ the call proof, room, the lock

def test_the_proof_keys_on_fork_self_and_the_exact_return_and_note_words():
    door = oc_seat.conductor_fork_door([RET, RET2], None)
    words = oc_seat._shell_words
    assert door.matches(words(f'bash x/oc_seat.sh fork --self --return "{RET}" --return "{RET2}"'))
    assert door.matches(words(f'oc.sh seat fork --self --return={RET} --return {RET2} --max 3000'))
    assert not door.matches(words(f'bash x/oc_seat.sh fork --self --return "{RET2}" --return "{RET}"'))   # order
    assert not door.matches(words(f'bash x/oc_seat.sh fork --self --return "{RET}"'))
    assert not door.matches(words(f'bash x/oc_seat.sh fork --self --return "{RET}" --return "{RET2}" --note "x"'))
    assert not door.matches(words(f'bash x/oc.sh seat quick --fork-self --title "{RET}"'))    # a Manager's call
    noted = oc_seat.conductor_fork_door([], "a chat message")
    assert noted.matches(words('bash x/oc_seat.sh fork --self --note "a chat message"'))
    assert not noted.matches(words('bash x/oc_seat.sh fork --self --note "another message"'))
    assert (door.who, door.needle) == ("Conductor", "--self")


def test_a_call_that_is_not_in_the_conductors_own_chain_is_refused(conducting, monkeypatch):
    fast_proof(monkeypatch)
    write(Path(conducting["host"].record["native_transcript_path_expected"]), conductor_call(RET2))
    with pytest.raises(SystemExit, match="no Bash call holding `fork --self` and exactly these --return and --note "
                                         "words is in the Conductor's own main chain.*Nothing started. Handle the "
                                         "return yourself"):
        oc_seat.start_conductor_fork(returns=[RET], note=None, environ=conducting["env"])
    assert conducting["started"] == []


def test_one_call_makes_one_fork_and_no_live_fork_cap_applies(conducting, monkeypatch):
    monkeypatch.setattr(oc_seat, "claimed_fork_calls", lambda host: set())   # isolate the in-lock check
    made = {"execution_id": "cc-made", "forked_from": CON, "owner": "gone", "state": "exited", "last_input_uuid": "m",
            "first_launched_at": NOW - 30, "labels": {"fork_call": "toolu_c1", "fork_source": "conductor"}}
    conducting["host"].rows = [made]
    with pytest.raises(SystemExit, match="this call already made a fork: cc-made .*one call makes one fork. "
                                         "Nothing started"):
        fork(conducting, RET)
    busy = [{"execution_id": f"cc-live{i}", "forked_from": CON, "owner": "host", "state": "ready",
             "native_session_state": "running", "last_input_uuid": "m", "first_launched_at": NOW - 60,
             "labels": {"fork_source": "conductor", "returns": RET, "fork_call": f"toolu_{i}"}} for i in range(13)]
    conducting["host"].rows = busy                              # thirteen live: the doctrine, not a refusal (§14)
    fork(conducting, RET)
    assert len(conducting["started"]) == 1


def test_a_live_fork_of_this_base_prints_the_beside_line_and_tells_the_new_fork(conducting, capsys):
    beside = {"execution_id": "cc-beside", "forked_from": CON, "owner": "host", "state": "ready",
              "native_session_state": "running", "last_input_uuid": "m", "first_launched_at": NOW - 120,
              "labels": {"fork_source": "conductor", "returns": f"{RET2} [ap:RET003]", "fork_call": "toolu_old"}}
    noted = {**beside, "execution_id": "cc-noted", "labels": {"fork_source": "conductor", "returns": "",
                                                              "fork_call": "toolu_older"}}
    other = {**beside, "execution_id": "cc-otherbase", "forked_from": "cc-someone-else"}
    conducting["host"].rows = [beside, noted, other]
    started = fork(conducting, RET)
    since = time.strftime("%H:%MZ", time.gmtime(NOW - 120))
    out = capsys.readouterr().out
    assert f"⚠️ beside: cc-beside on {RET2}, [ap:RET003], since {since}\n" in out
    assert f"⚠️ beside: cc-noted on a note, since {since}\n" in out and "cc-otherbase" not in out
    assert out.index(f"🍴 CONDUCTOR FORK {started.eid}") < out.index("⚠️ beside: cc-beside")
    assert conducting["started"][-1]["prompt"].endswith(
        f"\nBeside you: cc-beside is handling {RET2}, [ap:RET003] since {since}; cc-noted is handling a note since "
        f"{since}. Read ConductorState again just before each edit.")


def test_a_fork_registered_while_this_call_waits_for_the_start_lock_is_still_named_beside(conducting, monkeypatch,
                                                                                          capsys):
    """Two fork --self calls seconds apart (two Bash calls in one message): the list of live forks is read inside the
    start lock, where the other call's fork is already registered, so the base's print and the new fork's first
    message both name it. Read before the lock, both calls missed each other (R17, [ap:I8J26I])."""
    sibling = {"execution_id": "cc-sibling", "forked_from": CON, "owner": "host", "state": "ready",
               "native_session_state": "running", "last_input_uuid": "m", "first_launched_at": NOW - 2,
               "labels": {"fork_source": "conductor", "returns": RET2, "fork_call": "toolu_other"}}
    waiting = oc_claude.start

    def racing(**kw):
        conducting["host"].rows = [sibling]     # the other call's fork registers while this call waits for the lock
        return waiting(**kw)
    monkeypatch.setattr(oc_claude, "start", racing)
    fork(conducting, RET)
    since = time.strftime("%H:%MZ", time.gmtime(NOW - 2))
    assert f"⚠️ beside: cc-sibling on {RET2}, since {since}\n" in capsys.readouterr().out
    assert conducting["started"][-1]["prompt"].endswith(
        f"\nBeside you: cc-sibling is handling {RET2} since {since}. Read ConductorState again just before each edit.")


def test_past_the_room_the_conductor_is_told_to_hand_off_unless_it_insists(conducting, capsys):
    conducting["host"].ctx = {"ok": True, "fraction_used": 0.70, "window_tokens": 1_000_000}
    with pytest.raises(SystemExit) as refused:
        fork(conducting, RET)
    assert str(refused.value) == ("❌ the Conductor is at 70% of its window, past the 65% fork limit: hand off: your "
                                  "successor forks with a fresh window, or, in an emergency, run the same call again "
                                  "with `--allow-high-context`. Nothing started.")
    fork(conducting, RET, allow_high_context=True)
    assert "⚠️ forking at 70% of the Conductor's window, past the 65% limit (--allow-high-context)" in \
        capsys.readouterr().out
    conducting["host"].ctx = {"ok": False, "reason": "no completed model call yet in this generation"}
    fork(conducting, RET)                                       # unknown is not a refusal: one line, then on
    assert "the Conductor's context reading is unknown (no completed model call" in capsys.readouterr().out


def test_a_foreground_call_still_waits_and_says_how_to_run_it(conducting, capsys):
    started = fork(conducting, RET, background=False)
    assert started.background is False and "this call runs in the foreground" in capsys.readouterr().out


# ------------------------------------------------------------------------------------ refusals (§9.10 item 5)

@pytest.mark.parametrize("role,labels,words", [
    ("Manager", {}, "is a Manager session; a Manager forks itself with `oc.sh seat quick --fork-self"),
    ("worker", {"kind": "seat"}, "is a worker session; a worker or lead seat starts helpers"),
    ("helper", {}, "is a helper session"),
    ("base", {"kind": "seat"}, "is a base session"),
    ("worker", {"kind": "fork", "fork_source": "conductor"}, "is a fork, and a fork never forks"),
    ("worker", {"kind": "fork", "fork_source": "manager"}, "is a fork, and a fork never forks"),
])
def test_anyone_but_a_conductor_is_refused_in_plain_words(conducting, role, labels, words):
    conducting["host"].record.update(role=role, labels=labels)
    with pytest.raises(SystemExit) as refused:
        fork(conducting, RET)
    text = str(refused.value)
    assert text.startswith("❌ fork --self is a Conductor's own: " + CON) and words in text
    assert text.endswith("Nothing started.") and conducting["started"] == [] and conducting["registry"] == []


def test_every_other_refusal_says_nothing_started(conducting, monkeypatch):
    def refused(match, *, exc=SystemExit, **kw):
        with pytest.raises(exc, match=match):
            oc_seat.start_conductor_fork(returns=[RET], note=None, **{"environ": conducting["env"], **kw})
        assert conducting["started"] == []
    refused("runs only inside a Claude Code or Antigravity Conductor's own turn.*Nothing started", environ={})
    refused("runs only inside", environ={"CC_CONTEXT_EXECUTION_ID": CON})
    conducting["host"].health = {"seat_fork": 1, "manager_fork": 1}             # a host from before Conductor forks
    with pytest.raises(oc_backend.SeatError, match="predates Conductor forks.*Nothing started") as old:
        oc_seat.start_conductor_fork(returns=[RET], note=None, environ=conducting["env"])
    assert old.value.exit_code == oc_backend.EXIT_NO_HOST
    conducting["host"].health["conductor_fork"] = 1
    conducting["bound"] = ("cc-another", 8)
    refused(f"{CON} is not the live Conductor {re.escape(PROGRAM)}'s registry binds \\(its live row is cc-another, "
            "-008\\). Nothing started. Handle the return yourself")
    conducting["bound"] = None
    refused("it has no live row\\). Nothing started")
    conducting["bound"] = RuntimeError("daemon down")
    refused(f"the registry of {re.escape(PROGRAM)} could not be read \\(daemon down\\). Nothing started")
    conducting["bound"] = (CON, 7)
    conducting["host"].record["labels"] = {"kind": "conductor"}
    refused("carries no program_core and registry_n labels. Nothing started")


def test_an_opencode_conductor_is_refused_and_oc_manager_fork_is_never_called(conducting, monkeypatch):
    """R3/R12: the release sits at the runtime split (CONDUCTOR_FORK_OPENCODE_RELEASED, flipped True with U3 P2's
    tested doors, spec [ap:1AJIEE] §6.3); a build that re-darkens it restores this refusal by flipping it back."""
    assert oc_seat.CONDUCTOR_FORK_OPENCODE_RELEASED is True
    monkeypatch.setattr(oc_seat, "CONDUCTOR_FORK_OPENCODE_RELEASED", False)
    monkeypatch.setitem(sys.modules, "oc_manager_fork", None)   # any import of it would raise ImportError
    monkeypatch.setattr(oc_doorbell, "nearest_runtime", lambda env, pid=None: "opencode")
    for env in ({"OPENCODE_SESSION_ID": "ses_conductor"},      # an OpenCode shell, or the nearer of the two runtimes
                {"OPENCODE_SESSION_ID": "ses_conductor", "CC_CONTEXT_EXECUTION_ID": CON, "CC_CONTEXT_BINDING": "b"}):
        with pytest.raises(SystemExit) as refused:
            oc_seat.start_conductor_fork(returns=[RET], note=None, environ=env)
        assert str(refused.value) == ("❌ fork --self: the Conductor fork is not released on OpenCode yet; read the "
                                      "return yourself, as before. Nothing started.")
    assert conducting["started"] == []


def test_the_call_refuses_other_flags_a_bare_handle_and_an_empty_call(conducting):
    def args(**kw):
        return SimpleNamespace(**{"fork_self": True, "returns": [RET], "note": None, "max": None, "variant": None,
                                  "allow_high_context": False, "base": None, "socket": None, "parent_seat": None,
                                  "title": None, "no_wait": False, "timeout": None, "force": False, "target": None,
                                  "model": None, "row": None, "allow_gpt62": False, **kw})
    for flags, given in (({"socket": "[ap:S]"}, "--socket"), ({"no_wait": True}, "--no-wait"),
                         ({"timeout": 60}, "--timeout"), ({"model": "anthropic/claude-sonnet-5-5"}, "--model"),
                         ({"row": "IMPL.primary"}, "--row"), ({"target": 0.5}, "--target")):
        with pytest.raises(SystemExit, match=f"fork --self takes only --return, --note, --max, --variant and "
                                             f"--allow-high-context.*\\({given} given\\). Nothing started"):
            oc_seat.cmd_fork(args(**flags))
    with pytest.raises(SystemExit, match="--return takes the handle of an output that returned.*'RET001' given"):
        oc_seat.cmd_fork(args(returns=["RET001"]))
    with pytest.raises(SystemExit, match="needs at least one --return .* or a --note .*Nothing started"):
        oc_seat.cmd_fork(args(returns=[], note="  "))
    assert conducting["started"] == []


# ------------------------------------------------------------------------------------ the seat cap and the real start

def test_the_real_start_hands_the_cap_its_labels_and_an_older_host_is_exit_8(conducting, monkeypatch, tmp_path):
    """R2: the fork's own start passes its labels to quota_guard (which then never refuses it for the cap) and asks the
    host for no seats_below; oc_claude.start's sibling check refuses a self-fork on a host without conductor_fork."""
    seen = {}

    class Admitted(Exception):
        pass

    def quota(host, **kw):
        seen.update(kw)
        raise Admitted()
    monkeypatch.setattr(oc_claude, "start", REAL_START)
    monkeypatch.setattr(oc_claude, "start_lock", lambda host: nullcontext())
    monkeypatch.setattr(oc_claude, "quota_guard", quota)
    with pytest.raises(Admitted):
        fork(conducting, RET)
    assert seen["role"] == "worker" and oc_backend.conductor_fork(seen["labels"])
    labels = {"kind": "fork", "fork_source": "conductor"}
    assert oc_claude.launch_preconditions(SimpleNamespace(health={"launch_preconditions": 1}), role="worker",
                                          settings={"claude_max_seats": 5}, socket=None, enforce_quota=True,
                                          labels=labels) is None
    older = Host(conducting["host"].record, health={"seat_fork": 1, "manager_fork": 1})
    with pytest.raises(oc_backend.SeatError, match="predates Conductor forks.*Nothing started") as refused:
        REAL_START(model="claude-opus-5-5", effort="high", system_prompt=None, prompt="x", role="worker",
                   cwd=str(tmp_path), fork_from=CON, fork_self_binding="b", labels=labels, host=older)
    assert refused.value.exit_code == oc_backend.EXIT_NO_HOST


# ------------------------------------------------------------------------------------ its bell: the account (§9.2, §10)

class EndHost:
    def __init__(self):
        self.record = {"execution_id": FORK, "forked_from": CON,
                       "fork_base_call": {"usage": {"input_tokens": 2, "cache_read_input_tokens": 400_000,
                                                    "cache_creation_input_tokens": 1_000}},
                       "fork_first_call": {"usage": {"input_tokens": 3, "cache_read_input_tokens": 400_500,
                                                     "cache_creation_input_tokens": 4_000}}}
        self.ctx = {"ok": True, "occupancy_tokens": 431_000, "window_tokens": 1_000_000, "fraction_used": 0.431,
                    "target": {"fraction": 0.7, "source": "launch context_target", "crossed": False},
                    "label": "measured: as of the previous model call"}

    def call(self, method, **params):
        return {"state": self.record, "get_context_usage": self.ctx}[method]


def waits(code, text=""):
    seen = {}

    def wait(eid, *, max_s, tail, result_text, out, **kw):
        seen.update(eid=eid, max_s=max_s, tail=tail)
        out("⚙️  a progress line")
        if text:
            result_text.append(text)
        return code
    return wait, seen


ACCOUNT = "The worker landed its RESULT [ap:RET001]: green.\n- Decided: routine, no DECISION.\nRun now: nothing"


def test_the_bell_prints_the_account_whole_then_the_cache_line_and_the_final_context(monkeypatch, capsys):
    wait, seen = waits(oc_backend.EXIT_DONE, ACCOUNT)
    monkeypatch.setattr(oc_claude, "wait", wait)
    monkeypatch.setattr(oc_claude, "connect", lambda *a, **k: EndHost())
    code = oc_seat.conductor_fork_wait(FORK, max_s=3000)
    assert code == 0 and isinstance(code, oc_doorbell.Outcome)
    assert seen == {"eid": FORK, "max_s": 3000, "tail": oc_seat.FORK_RESULT_TAIL}
    out = capsys.readouterr().out.splitlines()
    assert out[0] == "── account ──" and "\n".join(out[1:4]) == ACCOUNT
    assert out[4].startswith(f"   🍴 forked from {CON} · first-turn cache HIT: read 400.5 KT of the base's 401.0 KT")
    assert out[5] == ("   final context: 431,000 / 1,000,000 (43%) · target 70% (launch context_target) · measured: "
                      "as of the previous model call")
    assert len(out) == 6 and "a progress line" not in "\n".join(out)


@pytest.mark.parametrize("code,text,exit_code", [(oc_backend.EXIT_ATTENTION, "", oc_backend.EXIT_ATTENTION),
                                                 (oc_backend.EXIT_DONE, "", oc_backend.EXIT_ATTENTION),
                                                 (oc_backend.EXIT_RUNNING, "", oc_backend.EXIT_RUNNING),
                                                 (oc_backend.EXIT_UNKNOWN, "", oc_backend.EXIT_UNKNOWN)])
def test_no_account_is_attention_and_a_running_or_unknown_fork_gets_its_re_arm(monkeypatch, capsys, code, text,
                                                                               exit_code):
    monkeypatch.setattr(oc_claude, "wait", waits(code, text)[0])
    got = oc_seat.conductor_fork_wait(FORK, max_s=60)
    out = capsys.readouterr().out
    assert int(got) == exit_code and "⚙️  a progress line" in out and "── account ──" not in out
    if exit_code == oc_backend.EXIT_ATTENTION:
        assert (f"⚠️ needs attention: Conductor fork {FORK} ended without its account. Look (`oc.sh seat info {FORK}`), "
                f"then fork again with the same --return and `--note 'fork {FORK} died on this return'`") in out
    if exit_code == oc_backend.EXIT_RUNNING:
        assert f"⏳ still running: {FORK}; re-arm with `{oc_doorbell.SEAT} wait --fork {FORK} --max 3000`." in out
    if exit_code in (oc_backend.EXIT_RUNNING, oc_backend.EXIT_UNKNOWN):
        assert f"wait --fork {FORK} --max 3000" in out


def test_the_call_waits_on_its_fork_and_wait_fork_rearms_a_conductor_forks_own_bell(conducting, monkeypatch, capsys):
    bells = []
    monkeypatch.setattr(oc_seat, "conductor_fork_wait", lambda fork, *, max_s: bells.append((fork, max_s)) or 0)
    args = SimpleNamespace(fork_self=True, returns=[RET], note=None, max=None, variant=None, allow_high_context=False)
    assert oc_seat.cmd_fork(args) == 0
    assert bells == [(conducting["started"][-1]["execution_id"], oc_seat.FORK_WAIT_MAX)]
    monkeypatch.setattr(oc_seat, "fork_wait", lambda *a, **k: pytest.fail("a Conductor fork rang a Manager's bell"))
    monkeypatch.setattr(oc_seat, "conductor_fork_of", lambda sid, claude: True)
    wait = SimpleNamespace(doorbell=None, max=3000, keep_others=False, force=False)
    assert oc_seat._wait_target(wait, FORK, True, None, True) == 0 and bells[-1] == (FORK, 3000)
    capsys.readouterr()
    assert oc_seat._wait_target(SimpleNamespace(**{**vars(wait), "doorbell": "launch"}), FORK, True, None, True) == 1
    refused = capsys.readouterr()                               # R18: refused as before, then its exit line
    assert "--doorbell belongs to a Manager fork's bell" in refused.err and refused.out == "🍴 fork exit 1\n"
    managers = []
    monkeypatch.setattr(oc_seat, "conductor_fork_of", lambda sid, claude: False)
    monkeypatch.setattr(oc_seat, "fork_wait", lambda fork, **kw: managers.append(fork) or 0)
    oc_seat._wait_target(wait, FORK, True, None, True)
    assert managers == [FORK]                                   # a Manager's fork keeps its own bell


def test_a_conductor_fork_is_told_from_its_labels(monkeypatch):
    rows = {FORK: {"labels": {"kind": "fork", "fork_source": "conductor"}},
            NOW_ID: {"labels": {"kind": "fork", "fork_source": "manager"}}}

    class Rows:
        def call(self, method, execution_id, **kw):
            if execution_id not in rows:
                raise oc_backend.SeatError("❌ Claude host state: ValueError: unknown exact execution ID")
            return rows[execution_id]
    monkeypatch.setattr(oc_claude, "connect", lambda *a, **k: Rows())
    assert oc_seat.conductor_fork_of(FORK, True) is True
    assert oc_seat.conductor_fork_of(NOW_ID, True) is False
    assert oc_seat.conductor_fork_of("cc-" + str(uuid.UUID(int=99)), True) is False   # unreadable: not one


NOW_ID = "cc-" + str(uuid.UUID(int=9))


# ------------------------------------------------------------------------------------ `forks` and the command line

def test_forks_lists_a_programs_conductor_forks_and_live_keeps_the_running_ones(monkeypatch, capsys):
    import oc_claude_view
    import oc_manager_fork
    members = {
        "cc-a": {"execution_id": "cc-a", "forked_from": CON, "owner": "gone", "state": "exited",
                 "first_launched_at": NOW - 600, "labels": {"fork_source": "conductor", "returns": RET,
                                                            "conductor_n": 7, "conductor_id": CON}},
        "cc-b": {"execution_id": "cc-b", "forked_from": CON, "owner": "host", "state": "ready",
                 "native_session_state": "running", "first_launched_at": NOW - 60,
                 "labels": {"fork_source": "conductor", "returns": "", "conductor_n": 7, "conductor_id": CON}},
        "cc-w": {"execution_id": "cc-w", "role": "worker", "owner": "host", "state": "ready",
                 "native_session_state": "running", "labels": {"kind": "seat"}}}
    asked = []
    monkeypatch.setattr(oc_claude, "connect", lambda *a, **k: object())
    monkeypatch.setattr(oc_claude_view, "observer_call", lambda host: "call")
    monkeypatch.setattr(oc_claude_view, "program_members", lambda call, core, known=(): asked.append(core) or members)
    # The OpenCode leg (CONDUCTOR_FORK_OPENCODE_RELEASED) is a fake too, never the live server: no OpenCode forks here.
    opencode = []
    monkeypatch.setattr(oc_manager_fork, "program_forks", lambda core: opencode.append(core) or [])
    assert oc_seat.cmd_forks(SimpleNamespace(root=PROGRAM, live=False)) == 0
    out = capsys.readouterr().out.splitlines()
    day = lambda at: time.strftime("%Y-%m-%d %H:%MZ", time.gmtime(at))  # noqa: E731
    assert out == [f"🍴 cc-a · base {CON} (Conductor -007) · returns: {RET} · started {day(NOW - 600)} · exited",
                   f"🍴 cc-b · base {CON} (Conductor -007) · returns: a note · started {day(NOW - 60)} · live"]
    assert oc_seat.cmd_forks(SimpleNamespace(root=f"{PROGRAM} · a title", live=True)) == 0
    assert capsys.readouterr().out.splitlines() == out[1:] and asked == ["PROGRM", "PROGRM"]
    monkeypatch.setattr(oc_claude_view, "program_members", lambda call, core, known=(): {})
    oc_seat.cmd_forks(SimpleNamespace(root=PROGRAM, live=True))
    assert capsys.readouterr().out == f"no live Conductor forks of {PROGRAM}\n"
    assert opencode == ["PROGRM", "PROGRM", "PROGRM"]


def test_forks_caps_finished_to_newest_10_while_keeping_every_live_fork_and_all_flag(monkeypatch, capsys):
    import oc_claude_view
    import oc_manager_fork
    members = {}
    # One older live fork plus 12 finished forks
    members["cc-live-old"] = {
        "execution_id": "cc-live-old", "role": "worker", "owner": "host", "state": "ready",
        "native_session_state": "running", "first_launched_at": NOW - 9000,
        "labels": {"fork_source": "conductor", "returns": RET, "conductor_n": 7, "conductor_id": CON},
    }
    for i in range(12):
        cid = f"cc-done-{i:02d}"
        members[cid] = {
            "execution_id": cid, "role": "worker", "owner": "gone", "state": "exited",
            "first_launched_at": NOW - 5000 + i * 60,
            "labels": {"fork_source": "conductor", "returns": RET, "conductor_n": 7, "conductor_id": CON},
        }
    monkeypatch.setattr(oc_claude, "connect", lambda *a, **k: object())
    monkeypatch.setattr(oc_claude_view, "observer_call", lambda host: "call")
    monkeypatch.setattr(oc_claude_view, "program_members", lambda call, core, known=(): members)
    monkeypatch.setattr(oc_manager_fork, "program_forks", lambda core: [])

    assert oc_seat.cmd_forks(SimpleNamespace(root=PROGRAM, live=False, all=False)) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 12  # 1 live + 10 newest finished + 1 cap line
    assert lines[0].startswith("🍴 cc-live-old ") and lines[0].endswith("· live")
    assert lines[1].startswith("🍴 cc-done-02 ") and lines[10].startswith("🍴 cc-done-11 ")
    assert lines[-1] == "+2 more finished · --all"

    # Exact cap boundary: 10 finished -> no cap line
    members_10 = {k: v for k, v in members.items() if k not in ("cc-done-00", "cc-done-01")}
    monkeypatch.setattr(oc_claude_view, "program_members", lambda call, core, known=(): members_10)
    assert oc_seat.cmd_forks(SimpleNamespace(root=PROGRAM, live=False, all=False)) == 0
    lines_10 = capsys.readouterr().out.splitlines()
    assert len(lines_10) == 11 and not any("--all" in ln for ln in lines_10)

    # --all shows all 13 with no cap line
    monkeypatch.setattr(oc_claude_view, "program_members", lambda call, core, known=(): members)
    assert oc_seat.cmd_forks(SimpleNamespace(root=PROGRAM, live=False, all=True)) == 0
    lines_all = capsys.readouterr().out.splitlines()
    assert len(lines_all) == 13 and lines_all[1].startswith("🍴 cc-done-00 ")
    assert not any("--all" in ln for ln in lines_all)


def cli(monkeypatch, *argv):
    monkeypatch.setattr(oc_seat.sys, "argv", ["oc_seat.py", *argv])
    out = io.StringIO()
    with redirect_stdout(out):
        result = oc_seat.main()
    return result, out.getvalue()


def test_the_command_line_routes_fork_self_without_a_manager_notice_and_keeps_fork_base(monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(oc_seat, "cmd_fork_self", lambda a: calls.append(a) or 0)
    monkeypatch.setattr(oc_doorbell, "manager_notice", lambda *a, **k: pytest.fail("a Conductor's door is no Manager's"))
    monkeypatch.setattr(oc_doorbell, "identify_caller", lambda *a, **k: pytest.fail("the door identified a Manager"))
    code, _ = cli(monkeypatch, "fork", "--self", "--return", RET, "--return", RET2, "--note", "n", "--max", "60",
                  "--variant", "max", "--allow-high-context")
    a = calls[-1]
    assert code == 0 and (a.fork_self, a.returns, a.note, a.max, a.variant, a.allow_high_context, a.base) == (
        True, [RET, RET2], "n", 60, "max", True, None)
    for argv in (("fork", "--self", "--base", "cc-x", "--return", RET), ("fork", "--socket", "[ap:S]"),
                 ("fork", "--base", "cc-x")):
        with pytest.raises(SystemExit) as refused:
            cli(monkeypatch, *argv)
        assert refused.value.code == 2, argv                     # argparse: --base and --self exclusive, one needed
    assert "--socket" in capsys.readouterr().err                 # fork --base still needs its socket
    forks = []
    monkeypatch.setattr(oc_seat, "cmd_forks", lambda a: forks.append((a.root, a.live)) or 0)
    cli(monkeypatch, "forks", PROGRAM, "--live")
    assert forks == [(PROGRAM, True)]


def test_the_door_and_its_bell_end_on_the_forks_exit_line_so_a_piped_call_still_shows_it(conducting, monkeypatch,
                                                                                        capsys):
    """R18 ([ap:S6HN3P]): the last line of `fork --self` and of `wait --fork` on a Conductor fork is `🍴 fork exit N`,
    N the process's exit code: 0 after the account, 4 for a fork that ended without one, and a refusal's 1 (a
    SystemExit) or 8 (a SeatError) after its message, which keeps its stream. `tail -1` of a piped call is the outcome."""
    monkeypatch.setattr(oc_doorbell, "identify_caller", lambda *a, **k: (None, None))
    monkeypatch.setattr(oc_seat, "_fork_end_lines", lambda fork: ["   the cache line"])
    monkeypatch.setattr(oc_claude, "wait", waits(oc_backend.EXIT_DONE, ACCOUNT)[0])
    code, out = cli(monkeypatch, "fork", "--self", "--return", RET)
    assert code == 0 and "── account ──" in out and out.splitlines()[-2:] == ["   the cache line", "🍴 fork exit 0"]
    monkeypatch.setattr(oc_claude, "wait", waits(oc_backend.EXIT_ATTENTION)[0])
    monkeypatch.setattr(oc_seat, "conductor_fork_of", lambda sid, claude: True)
    code, out = cli(monkeypatch, "wait", "--fork", FORK, "--max", "60")
    assert code == oc_backend.EXIT_ATTENTION and "needs attention" in out and out.splitlines()[-1] == "🍴 fork exit 4"
    capsys.readouterr()
    code, out = cli(monkeypatch, "fork", "--self", "--return", "RET001")                # a refusal: SystemExit
    assert code == 1 and out.splitlines()[-1] == "🍴 fork exit 1"
    assert "--return takes the handle of an output that returned" in capsys.readouterr().err
    conducting["host"].health = {"seat_fork": 1, "manager_fork": 1}                     # a SeatError: an older host
    code, out = cli(monkeypatch, "fork", "--self", "--return", RET)
    assert code == oc_backend.EXIT_NO_HOST and out.splitlines()[-1] == "🍴 fork exit 8"
    assert "predates Conductor forks" in capsys.readouterr().err
