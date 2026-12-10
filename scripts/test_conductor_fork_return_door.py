"""A return-triggered Conductor fork's doors, offline (U3 P2, spec [ap:1AJIEE] §§5.2, 6.3–6.4): the armed engine
record resolved read-only from a real temporary engine store, the launcher parser (`oc.sh seat fork
--return-action`), one-use proof and candidate (a correct arm/episode/action/tenure/candidate admits once; a replay
adopts the same id; a different candidate is an input conflict; a wrong target, a cancelled or superseded arm
starts nothing), no fabricated base environment or binding (the return proof is never a self-binding), and the
manual door's current-turn proof kept distinct. Fakes only: no host, Workflowy, stdin or network; the engine store
is real (a temporary OC_ENGINE_DIR), armed as the engine's return loop would arm it."""
import json

from test_switchboard_conductor_forks import env, manual_transfer_half  # noqa: F401  (P3's half)
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

import conductor_fork_return
import oc_backend
import oc_claude
import oc_common
import oc_seat
from engine.store import Store
from engine.switchboard import watches
from test_oc_seat_conductor_fork import conducting  # noqa: F401  (the manual door's fixture, reused here)

CON = "cc-" + str(uuid.UUID(int=7))
RETURNS = ["ep-22dd-1", "ep-22dd-2"]
PROGRAM = "[ap:PROGRM]"
PACKET = ("== the return notice ==\n[ap:RET001] landed its Result: 7 passed, 0 failed; the contract's §6 is met.\n"
          "== current state ==\nNow: U3 P2. Owed: the OpenCode door.\n")
ACTION = "rf_2c0ffee1"


def arm(tmp_path, monkeypatch, *, phase="armed", action=ACTION, **over):
    """A real temporary engine store with one live watch whose body carries the armed return-fork action, exactly
    where spec [ap:1AJIEE] §5.2 puts the arm (sb_watches.body); the engine's return loop writes it at arming."""
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path / "engine"))
    monkeypatch.setenv("OC_CONDUCTOR_FORK_RETURN_DIR", str(tmp_path / "receipts"))
    record = {"schema_version": 1, "action": action, "program": PROGRAM, "attempt": 1,
              "candidate": "cand-77aa", "native_id": None, "variant": None, "nonce_hash": None,
              "packet": PACKET, "phase": phase,
              "base": {"id": CON, "number": 7, "generation": 4}, "returns": list(RETURNS)}
    record.update(over)
    store = Store.open()
    try:
        watches.ensure(store)
        row, _, _ = watches.register(store, key=f"w-{action}", target=CON, program=PROGRAM, by="test")
        with store.write("sb") as tx:
            tx.execute("UPDATE sb_watches SET body=? WHERE id=?",
                       (json.dumps({"conductor": True, "return_fork": record}), row["id"]))
    finally:
        store.close()
    return record


def rearmed(tmp_path, record, **over):
    """Rewrite the arm's body (the engine updating its own record): a phase change, a new candidate, a stale
    generation — whatever the case under test needs."""
    store = Store.open()
    try:
        with store.write("sb") as tx:
            row = tx.execute("SELECT id, body FROM sb_watches WHERE state <> 'closed'").fetchone()
            body = json.loads(row["body"])
            body["return_fork"] = {**body["return_fork"], **over}
            tx.execute("UPDATE sb_watches SET body=? WHERE id=?", (json.dumps(body), row["id"]))
            return body["return_fork"]
    finally:
        store.close()


class Host:
    """The Conductor's own host record, its state reads, its context reading and its program members."""

    def __init__(self, record):
        self.health = {"seat_fork": 1, "manager_fork": 1, "conductor_fork": 1, "return_fork": 1}
        self.record, self.members, self.states = record, {}, {}
        self.ctx = {"ok": True, "fraction_used": 0.30, "window_tokens": 1_000_000}

    def call(self, method, **params):
        params.pop("wait", None)
        if method == "state":
            eid = params["execution_id"]
            if eid == self.record["execution_id"]:
                return self.record
            return self.states.get(eid, {})
        if method == "get_context_usage":
            return self.ctx
        raise AssertionError(method)


@pytest.fixture
def returning(tmp_path, monkeypatch):
    record = {"execution_id": CON, "role": "conductor", "cwd": str(tmp_path), "generation": 4, "program": PROGRAM,
              "requested_model": "claude-opus-5-5", "requested_effort": "xhigh", "context_target": 0.70,
              "labels": {"kind": "conductor", "registry_n": 7, "program_core": "PROGRM", "title": "the program"},
              "owner": "host", "state": "ready", "primary_turn_open": False, "native_session_state": "idle",
              "native_uuid": CON[3:]}
    host = Host(record)
    state = {"host": host, "started": [], "registry": []}

    async def current_conductor(program, **kw):
        state["registry"].append(program)
        return (CON, 7)
    monkeypatch.setattr(oc_common, "current_conductor", current_conductor)
    monkeypatch.setattr(oc_claude, "connect", lambda *a, **k: host)
    monkeypatch.setattr(oc_claude, "exact_id", lambda handle, host=None: handle)
    monkeypatch.setattr(oc_seat, "stamp_sender", lambda: (CON, "conductor"))

    import oc_claude_view
    monkeypatch.setattr(oc_claude_view, "observer_call", lambda h: "observer")
    monkeypatch.setattr(oc_claude_view, "program_members", lambda call, core, known=(): dict(state["host"].members))

    def start(**kw):
        state["started"].append(kw)
        kw["on_id"](kw["execution_id"], {})
        return {"message_uuid": "abcdef0123", "acknowledged": True}
    monkeypatch.setattr(oc_claude, "start", start)
    return state


def proof_of(record):
    return {"schema_version": 1, "action": record["action"], "attempt": record["attempt"],
            "candidate": record["candidate"], "program": record["program"], "returns": list(record["returns"]),
            "base": {"id": CON, "number": 7, "generation": 4}}


def fork_row(eid, labels):
    return {"execution_id": eid, "labels": labels, "first_launched_at": 1_800_000_000.0}


# --------------------------------------------------------------------------- the proof is one-use


def test_wait_bound_proof_and_candidate_are_one_use(tmp_path, monkeypatch, returning, capsys):
    record = arm(tmp_path, monkeypatch)
    first = oc_seat.start_return_conductor_fork(ACTION)
    kw = returning["started"][0]
    assert first["execution_id"] == kw["execution_id"] and first["adopted"] is False
    assert first["action"] == ACTION and first["attempt"] == 1 and first["candidate"] == "cand-77aa"
    assert (kw["role"], kw["fork_from"], kw["socket"], kw["cwd"], kw["program"]) == (
        "worker", CON, None, returning["host"].record["cwd"], PROGRAM)
    # the distinct proof: the identity facts ride the launch; no self-binding, no fabricated call identity
    assert kw["fork_return_proof"] == proof_of(record) and kw.get("fork_self_binding") is None
    labels = kw["labels"]
    assert {k: labels[k] for k in ("kind", "fork_source", "forked_from", "fork_point", "fork_action",
                                   "fork_attempt", "fork_creation_key", "fork_return_ids", "program",
                                   "program_core", "conductor_n", "conductor_id")} == {
        "kind": "fork", "fork_source": "conductor", "forked_from": CON, "fork_point": "return",
        "fork_action": ACTION, "fork_attempt": 1, "fork_creation_key": "cand-77aa",
        "fork_return_ids": json.dumps(RETURNS), "program": PROGRAM, "program_core": "PROGRM",
        "conductor_n": 7, "conductor_id": CON}
    assert type(labels["fork_attempt"]) is int and "returns" not in labels and "fork_call" not in labels
    assert labels["title"] == f"{PROGRAM}-007 ▸ 🍴 Conductor fork · return ×2 (attempt 1)"
    assert labels["launcher"] == "oc_seat.fork_return_conductor" and labels["row"] == "CONDUCTOR.fork"
    assert len(labels) <= 32
    # the common packet prompt: the stored packet verbatim, the identity, the one work instruction
    prompt = kw["prompt"]
    assert (f"forked at a worker's return: the engine's proved return action {ACTION} (attempt 1) for "
            f"{', '.join(RETURNS)}") in prompt
    assert f"--- the return packet, exactly as the engine stored it for this action ---\n{PACKET}\n" \
           "--- end of the return packet ---" in prompt
    assert "write U1's one return page" in prompt and "CONDUCTOR PAGE · [ap:PAGE]" in prompt
    assert "no separate account" in prompt and prompt == conductor_fork_return.conductor_fork_return_prompt(
        sid=kw["execution_id"], base=CON, n=7, program=PROGRAM, record=record, runtime="claude")
    # the retained first-send receipt, and no fabricated base environment anywhere
    assert json.loads((tmp_path / "receipts" / f"{ACTION}.json").read_text()) == {
        f"attempt:1": {"state": "sent", "id": kw["execution_id"], "message": "abcdef0123", "candidate": "cand-77aa"}}
    out = capsys.readouterr().out
    assert "the-binding" not in out and "CC_CONTEXT" not in out and "first message abcdef01" in out

    # the replay adopts the same id: a fork already carrying the action and attempt is found by its labels
    returning["host"].members["fork"] = fork_row(kw["execution_id"], labels)
    again = oc_seat.start_return_conductor_fork(ACTION)
    assert again["execution_id"] == first["execution_id"] and again["adopted"] is True
    assert len(returning["started"]) == 1                                  # never a second launch
    assert "adopting it" in capsys.readouterr().out

    # a different candidate under the same action and attempt is an input conflict: nothing starts
    rearmed(tmp_path, record, candidate="cand-9999")
    with pytest.raises(SystemExit, match="input conflict, never a second fork"):
        oc_seat.start_return_conductor_fork(ACTION)
    assert len(returning["started"]) == 1

    # a wrong target, a stale tenure and a cancelled arm all start nothing
    rearmed(tmp_path, record, candidate="cand-77aa", base={"id": "cc-" + str(uuid.UUID(int=99)), "number": 7,
                                                            "generation": 4})
    with pytest.raises(SystemExit, match="is not on the host"):
        oc_seat.start_return_conductor_fork(ACTION)
    rearmed(tmp_path, record, base={"id": CON, "number": 8, "generation": 4})
    with pytest.raises(SystemExit, match="does not carry the arm's program and Conductor number"):
        oc_seat.start_return_conductor_fork(ACTION)
    rearmed(tmp_path, record, base={"id": CON, "number": 7, "generation": 3})
    with pytest.raises(SystemExit, match="generation 3 is stale: .* is at generation 4"):
        oc_seat.start_return_conductor_fork(ACTION)
    for phase, words in (("cancelled", "the arm is cancelled"), ("superseded", "the arm is superseded"),
                         ("settled", "the arm is settled")):
        arm(tmp_path, monkeypatch, phase=phase, action=f"{ACTION}-{phase}")
        with pytest.raises(SystemExit, match=words):
            oc_seat.start_return_conductor_fork(f"{ACTION}-{phase}")
    assert len(returning["started"]) == 1


def test_an_unknown_launch_outcome_retains_the_id_and_a_replay_never_creates_another(tmp_path, monkeypatch,
                                                                                     returning):
    """A lost launch reply keeps the retained candidate receipt allocated, so a replay queries that exact id and
    refuses to create a second fork; once the fork is on the host the replay adopts it by its labels."""
    arm(tmp_path, monkeypatch)

    def unknown(**kw):
        kw["on_id"](kw["execution_id"], {})
        raise oc_backend.SeatError(f"❌ {kw['execution_id']}: the launch's outcome is unknown (IPC reply lost). "
                                   "Check `oc.sh seat info`; never relaunch the same id.", oc_backend.EXIT_UNKNOWN)
    monkeypatch.setattr(oc_claude, "start", unknown)
    with pytest.raises(oc_backend.SeatError, match="outcome is unknown"):
        oc_seat.start_return_conductor_fork(ACTION)
    eid = json.loads((tmp_path / "receipts" / f"{ACTION}.json").read_text())["attempt:1"]["id"]
    assert json.loads((tmp_path / "receipts" / f"{ACTION}.json").read_text())["attempt:1"]["state"] == "allocated"

    monkeypatch.setattr(oc_claude, "start", lambda **kw: pytest.fail("a replay must never create a second fork"))
    with pytest.raises(SystemExit, match=f"earlier launch of {eid} is neither on the host nor settled"):
        oc_seat.start_return_conductor_fork(ACTION)
    # the fork is actually on the host: the replay adopts it (never a second native owner)
    returning["host"].states[eid] = {"execution_id": eid, "role": "worker",
                                     "labels": {"kind": "fork", "fork_source": "conductor", "fork_action": ACTION,
                                                "fork_attempt": 1, "fork_creation_key": "cand-77aa"}}
    adopted = oc_seat.start_return_conductor_fork(ACTION)
    assert adopted["execution_id"] == eid and adopted["adopted"] is True


def test_a_reserved_native_id_and_the_room_rule(tmp_path, monkeypatch, returning):
    reserved = "cc-" + str(uuid.UUID(int=42))
    arm(tmp_path, monkeypatch, native_id=reserved, variant="max")
    first = oc_seat.start_return_conductor_fork(ACTION)
    assert first["execution_id"] == reserved == returning["started"][0]["execution_id"]
    assert returning["started"][0]["effort"] == "max"                       # the stored choice, no model change
    assert returning["started"][0]["model"] == "claude-opus-5-5"
    # the existing room rule still guards the door: a base past it refuses before any launch
    returning["host"].ctx = {"ok": True, "fraction_used": 0.90, "window_tokens": 1_000_000}
    arm(tmp_path, monkeypatch, action=f"{ACTION}-2")
    with pytest.raises(SystemExit, match="hand off: your successor forks with a fresh window"):
        oc_seat.start_return_conductor_fork(f"{ACTION}-2")
    assert len(returning["started"]) == 1


def test_the_launcher_parser_takes_only_the_action_id(tmp_path, monkeypatch, returning, capsys):
    arm(tmp_path, monkeypatch)
    seen = []
    real = oc_seat.start_return_conductor_fork
    monkeypatch.setattr(oc_seat, "start_return_conductor_fork",
                        lambda action, **kw: seen.append(action) or {"execution_id": "cc-x", "action": action,
                                                                     "attempt": 1, "candidate": "c", "backend":
                                                                     "claude", "adopted": False})
    a = SimpleNamespace(fork_self=False, return_action=ACTION, no_wait=True, socket=None, parent_seat=None,
                        title=None, returns=None, note=None, max=None, timeout=None, force=False, target=None,
                        variant=None, model=None, row=None, allow_gpt62=False, allow_high_context=False, base=None)
    assert oc_seat.cmd_fork(a) == 0 and seen == [ACTION]
    assert "the engine watches it: no doorbell was rung" in capsys.readouterr().out
    a2 = SimpleNamespace(**{**a.__dict__, "return_action": f"{ACTION}-x", "socket": "[ap:S]"})
    with pytest.raises(SystemExit, match="takes only the engine's action id.*--socket given"):
        oc_seat.cmd_fork_return(a2)
    # a pending base leaves the action pending with the engine (exit 2), no attempt spent
    a3 = SimpleNamespace(**{**a.__dict__, "return_action": ACTION})
    monkeypatch.setattr(oc_seat, "start_return_conductor_fork",
                        lambda action, **kw: (_ for _ in ()).throw(conductor_fork_return.Pending("cc-b is working")))
    assert oc_seat.cmd_fork_return(a3) == oc_backend.EXIT_RUNNING
    assert "stays pending with the engine" in capsys.readouterr().out


# ----------------------------------------------------- the manual door's proof stays distinct


def test_manual_and_return_proofs_remain_distinct(conducting, monkeypatch, tmp_path, env):
    """P2's half of spec [ap:1AJIEE] §9.1's row: the manual door keeps its genuine current-turn proof (the call in
    the Conductor's transcript, manager_fork_call with conductor_fork_door, its 600 s call-age rule), and launches
    with exactly that — fork_self_binding, fork_point call, no return proof and no fork_action; the return door
    (test_wait_bound_proof_and_candidate_are_one_use above) launches with the engine's armed proof and no binding.
    Both doors went live together (CONDUCTOR_FORK_OPENCODE_RELEASED). The episode transfer, one U1 page and one
    delta behind them are P3's chain, not this door."""
    from test_oc_seat_conductor_fork import conductor_call, fast_proof, fork, write

    state = conducting
    manual = fork(state, "[ap:RET001]")
    mkw = state["started"][-1]
    assert manual.eid == mkw["execution_id"]
    assert mkw.get("fork_self_binding") == "the-binding" and "fork_return_proof" not in mkw
    labels = mkw["labels"]
    assert labels["fork_point"] == "call" and "fork_action" not in labels and "fork_return_ids" not in labels
    assert oc_seat.CONDUCTOR_FORK_OPENCODE_RELEASED is True      # both doors released together, P2's one line
    # the manual door still proves its call: a transcript without this fork --self call refuses, Nothing started
    fast_proof(monkeypatch)
    state["host"].record["native_transcript_path_expected"] = write(
        tmp_path / "quiet.jsonl", conductor_call("[ap:OTHER]"))
    with pytest.raises(SystemExit, match="Nothing started"):
        oc_seat.start_conductor_fork(returns=["[ap:RET001]"], note=None, environ=state["env"])
    assert oc_seat.FORK_CALL_MAX_AGE_S == 600.0                 # the 600 s call-age rule stays the manual door's own
    manual_transfer_half(env, monkeypatch)                      # P3's half: the engine's serial transfer


