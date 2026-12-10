"""U3 Leg 5, P3's manual retry and Antigravity/OpenCode manual doors ([ap:1AJIEE] §§5.2, 6.3–6.5):
1. A manual fork action's definite failed attempt 1 gets one automatic retry through P2's return door (without base
   approval), even though its lane-2 delivered watch is closed; a second failure wakes the base once with both
   attempts and never launches a third; a succeeding retry settles U1 once; manual attempt 1, closed automatic
   watches and cancelled actions remain refused by resolve_return_action.
2. An adopted Antigravity or OpenCode Conductor's `fork --self` transfers the current wake's delivered episodes into
   the same serial fork_return lane and launches attempt 1 at its turn with the common page prompt; non-adopted or
   no-delivery calls keep today's §9.6 fork unchanged.

Every engine test runs against a real temporary on-disk SQLite store (OC_ENGINE_DIR) with NO mock on
`conductor_fork_return._engine_arm`, so `Store.reader()` executes the real production read path.
"""
from __future__ import annotations

import json
import uuid
from types import SimpleNamespace

import pytest

import conductor_fork_return
import oc_agy
import oc_common
import oc_manager_fork
import oc_seat
import test_engine_switchboard as base
from engine.door import Door
from engine.store import Store
from engine.switchboard import Switchboard, digest, return_actions, return_lanes, watches
from test_conductor_bookkeeping_forms import run_block
from test_engine_switchboard import T0
from test_oc_manager_fork import CALL, ENTRY, ME as OC_ME, NEW as OC_NEW, NEXT as OC_NEXT, conducting as oc_conducting, native  # noqa: F401
from test_oc_seat_conductor_fork import CON, PROGRAM, RET, conducting, fork  # noqa: F401
from test_switchboard_conductor_forks import (Native, episode_of, fork_page, fork_rows, forks, qualify, receipt,
                                              run_child, switchboard_verb)
from test_switchboard_return_lanes import _QuietDoor

AGY_CON = "agy-" + str(uuid.UUID(int=17))


class _BackendAdapter(base.Adapter):
    def __init__(self, backend: str, prefix: str):
        super().__init__()
        self.backend = backend
        self._prefix = prefix

    def mint(self):
        n = len(self.sent) + len(self.seen)
        if self.backend == "antigravity":
            return str(uuid.UUID(int=1000 + n))
        return f"{self._prefix}{n}"


@pytest.fixture()
def file_env(monkeypatch, tmp_path):
    """Real on-disk engine store at OC_ENGINE_DIR (conftest's tmp_path/engine), real Switchboard, real U2 dispatcher,
    real `conductor_fork_return._engine_arm` (Store.reader(), never monkeypatched)."""
    F = forks()
    spawns: list = []

    def spy(store, row, *, now=None):
        spawns.append({"id": row["id"], "kind": row["kind"], "rule": row.get("rule"), "key": row["key"]})
        return return_actions.annotate(store, row["id"], spawn={"pid": 700000, "start": 1, "at": now or T0}) or row

    store = Store.open()
    meta = base.Meta()
    claude_ad = _BackendAdapter("claude", "u")
    agy_ad = _BackendAdapter("antigravity", "agy")
    oc_ad = _BackendAdapter("opencode", "msg_lane2_")
    door = Door(store, {"claude": claude_ad, "antigravity": agy_ad, "opencode": oc_ad})
    seats = base.Seats(door)
    quiet = {"look": lambda target: {"phase": "running"}, "settle": lambda now: {},
             "ring": lambda w, ring, now: pytest.fail(f"no Manager-on-duty ring here: {ring}"),
             "alert": lambda text, **kw: pytest.fail(f"no alert to the Manager on duty here: {text}")}
    sb = Switchboard(store, seats, meta, world={"note": lambda h: notes_by.get(h, ""), "restarts": lambda: [],
                                                "spawn_action": spy, "door": _QuietDoor(), **quiet})
    sb.step(T0 - 10)
    sb.on(by="test", why="fixture program", program=PROGRAM)
    meta.conductor = CON

    notes_by = {"[ap:STATE]": "```yaml\nconductor_state:\n  next_step: Collect the leg.\n```\n",
                "[ap:JOBPAGE]": fork_page(0, returns=["prior"]).replace("Collect the next leg.",
                                                                        "Build the parser, then stop.")}
    env = type("Env", (), {})()
    env.F, env.sb, env.store, env.meta = F, sb, store, meta
    env.adapters = {"claude": claude_ad, "antigravity": agy_ad, "opencode": oc_ad}
    env.adapter = claude_ad
    env.spawns, env.notes, env.ops = spawns, notes_by, []
    env.children = {}                    # {handle: [{"handle", "title"}]}: the packet's report-detail inventory
    env.native = Native(env)
    env.policy = {"conductor_fork": "heavy"}

    monkeypatch.setattr(return_lanes, "BOARD", lambda s: sb)
    monkeypatch.setattr(return_lanes, "NOTE_READER", lambda handle: notes_by.get(handle, ""))
    monkeypatch.setattr(return_lanes, "POLICY_READER", lambda program: {"return_loop": "adopted", **env.policy})
    monkeypatch.setattr(return_lanes, "OBSERVATION_FILE", lambda program: str(tmp_path / "returns.jsonl"))
    monkeypatch.setattr("conductor_bookkeeping.seat_return_evidence",
                        lambda target, *, program: {"program": program, "return_id": f"ret-{target}",
                                                    "returned_at": "2026-12-06T00:00:00Z", "kind": "seat",
                                                    "target_session": target, "completion_id": "idle-owned",
                                                    "completion_basis": "fixture evidence"})
    monkeypatch.setattr(F, "BASE_CONTEXT", lambda session: 0.30)
    monkeypatch.setattr(F, "OUTPUT_SIZE", lambda handle: {"bytes": 31_000, "metric": "subtree_utf8_bytes",
                                                          "basis": "fixture size-only read"})
    monkeypatch.setattr(F, "BASE_FACTS", lambda session: {"generation": 4, "model": "claude-opus-5-5",
                                                          "variant": "xhigh", "variants": ["high", "xhigh", "max"]})
    monkeypatch.setattr(F, "STATE_READER", lambda program: {"handle": "[ap:STATE]", "note": notes_by["[ap:STATE]"]})
    monkeypatch.setattr(F, "LAUNCH", lambda action_id: env.native.launch(action_id))
    monkeypatch.setattr(F, "FORK_WAIT", lambda session, max_s: env.native.wait(session, max_s))
    monkeypatch.setattr(F, "FIND_PAGE", lambda program, action, attempt: None)
    monkeypatch.setattr(F, "WORKFLOWY", lambda: (_ for _ in ()).throw(RuntimeError("no live Workflowy")))
    monkeypatch.setattr(F, "CHILDREN", lambda handle: env.children.get(handle, []), raising=False)
    monkeypatch.setattr(F, "USAGE_LEDGER", str(tmp_path / "no-usage-ledger.sqlite"))
    monkeypatch.setattr(F, "RUN_OPERATION", lambda page: env.ops.append(page) or receipt(page))
    monkeypatch.setattr(Switchboard, "open", lambda *a, **k: sb)
    monkeypatch.setattr("oc_switchboard.VERB", switchboard_verb)
    try:
        yield env
    finally:
        store.close()


def _deliver_lane2(env, session_name: str, *, base_session: str, monkeypatch, at: float = T0 + 60):
    env.meta.conductor = base_session
    monkeypatch.setattr(env.F, "BASE_CONTEXT", lambda session: 0.50)   # heavy not selected -> lane 2 delivers
    said, rid = qualify(env, session_name, program=PROGRAM, at=at)
    assert "lane 2" in said
    ep = episode_of(env, rid)
    lane2 = ep["observation"]["value"]
    assert lane2["base_session"] == base_session and lane2["input_id"]
    return rid, lane2


def _watch_state_of(env, rid: str) -> str:
    for r in env.store.read("SELECT * FROM sb_watches WHERE rule='return_route'"):
        for ep in return_lanes._episode_records(watches.view(r)).values():
            if ep.get("return_id") == rid:
                return r["state"]
    raise AssertionError(f"watch for {rid} not found")


# ---------------------------------------------------------------- item 1: manual fork action's one automatic retry


def test_manual_action_automatic_retry_starts_once_and_hands_back_on_second_failure(conducting, file_env, monkeypatch):
    """U3-L4-G1: a manual action whose lane-2 watch is closed gets exactly one automatic retry on definite failure of
    attempt 1, through P2's real read-only resolver, with no base approval; a second failure wakes the base once with
    both attempts and never starts a third."""
    env = file_env
    rid, lane2 = _deliver_lane2(env, "ses_mr1", base_session=CON, monkeypatch=monkeypatch)
    assert _watch_state_of(env, rid) == "closed"                     # lane-2 delivery closed the watch
    conducting["host"].record["last_input_uuid"] = lane2["input_id"]

    attempt1_refused = []

    def pause(_seconds):
        aid = fork_rows(env, PROGRAM)[-1]["id"]
        run_child(env, aid)
        # Attempt 1 belongs to the manual door, never P2's return door.
        with pytest.raises(SystemExit, match="Nothing started"):
            conductor_fork_return.resolve_return_action(str(aid))
        attempt1_refused.append(aid)

    monkeypatch.setattr(oc_seat, "_turn_pause", pause)
    started = fork(conducting, RET, variant="max")
    row, = fork_rows(env, PROGRAM)
    assert attempt1_refused == [row["id"]]
    run_child(env, row["id"])                                        # advances manual attempt 1 -> running
    ev1 = return_actions._row(env.store, row["id"], by_id=True)["evidence"]
    assert ev1["phase"] == "running" and ev1["attempt"] == 1
    assert ev1["attempts"][0]["native_id"] == started.eid
    sent_before = len(env.adapter.sent)                              # only the original lane-2 wake so far

    # Attempt 1 definitely fails with no landed page -> automatic retry through P2's real Store.reader() resolver
    env.native.fails(started.eid)
    run_child(env, row["id"])
    assert [l["attempt"] for l in env.native.launched] == [2], return_actions._row(env.store, row["id"], by_id=True)
    second = env.native.launched[-1]
    assert len(env.adapter.sent) == sent_before                      # zero base approval / zero base wake
    assert second["candidate"] != ev1["attempts"][0]["candidate"]
    assert started.eid in second["packet"] and "attempt 1" in second["packet"]
    assert second["variant"] == "max"                                # keeps the Conductor's chosen manual variant
    ev2 = return_actions._row(env.store, row["id"], by_id=True)["evidence"]
    assert ev2["phase"] == "running" and [a["attempt"] for a in ev2["attempts"]] == [1, 2]
    assert ev2["attempts"][0]["outcome"] == "failed" and ev2["attempts"][1]["native_id"] == second["id"]

    # Attempt 2 also definitely fails -> wakes base once with BOTH attempts; no third launch ever
    env.native.fails(second["id"])
    run_child(env, row["id"])
    assert len(env.adapter.sent) == sent_before + 1
    session, text = env.adapter.sent[-1]
    assert session == CON and started.eid in text and second["id"] in text and rid in text
    done = return_actions._row(env.store, row["id"], by_id=True)
    assert done["state"] == "failed" and done["evidence"]["phase"] == "handed_back"
    assert episode_of(env, rid)["state"] == "handled"
    with pytest.raises(SystemExit, match="the arm is settled"):
        conductor_fork_return.resolve_return_action(str(row["id"]))
    run_child(env, row["id"])
    assert len(env.native.launched) == 1 and len(env.adapter.sent) == sent_before + 1


def test_manual_action_automatic_retry_succeeds_and_guards_closed_and_cancelled_arms(conducting, file_env, monkeypatch):
    """A succeeding manual retry executes U1 once and settles its arm; closed automatic watches and cancelled manual
    actions stay refused; resolve_return_action never mutates the engine store."""
    env = file_env
    rid, lane2 = _deliver_lane2(env, "ses_mr2", base_session=CON, monkeypatch=monkeypatch)
    conducting["host"].record["last_input_uuid"] = lane2["input_id"]
    monkeypatch.setattr(oc_seat, "_turn_pause", lambda _s: run_child(env, fork_rows(env, PROGRAM)[-1]["id"]))
    started = fork(conducting, RET)
    row, = fork_rows(env, PROGRAM)
    run_child(env, row["id"])
    env.native.fails(started.eid)
    run_child(env, row["id"])
    assert [l["attempt"] for l in env.native.launched] == [2]
    retry_id = env.native.launched[-1]["id"]

    # Read-only guarantee: resolve_return_action does not alter the action's evidence
    before = return_actions._row(env.store, row["id"], by_id=True)["evidence"]
    arm = conductor_fork_return.resolve_return_action(str(row["id"]))
    assert arm["attempt"] == 2 and arm["action"] == str(row["id"])
    assert return_actions._row(env.store, row["id"], by_id=True)["evidence"] == before

    # Attempt 2 writes a valid page -> U1 executes once, 1 delta queued, episode keeps lane-2 input + retry session
    run = run_block(program=PROGRAM, producer={"kind": "fork", "session": retry_id, "conductor_number": 7,
                                               "base_session": CON})
    env.notes["[ap:MRPG]"] = fork_page(row["id"], attempt=2, returns=[rid], run=run)
    env.native.lands(retry_id, "[ap:MRPG]")
    run_child(env, row["id"])
    done = return_actions._row(env.store, row["id"], by_id=True)
    assert done["state"] == "done" and env.ops == ["[ap:MRPG]"]
    assert len([q for q in digest.queued(env.store, PROGRAM) if q.get("source_key") == f"fork:{row['id']}:delta"]) == 1
    value = episode_of(env, rid)["observation"]["value"]
    assert value["handler"] == "fork" and value["fork_session"] == retry_id and value["input_id"] == lane2["input_id"]
    with pytest.raises(SystemExit, match="the arm is settled"):
        conductor_fork_return.resolve_return_action(str(row["id"]))

    # Closed automatic watch MUST stay refused (never falls back to sb_actions for automatic actions)
    monkeypatch.setattr(env.F, "BASE_CONTEXT", lambda session: 0.30)
    qualify(env, "ses_auto_closed", program=PROGRAM, at=T0 + 120)
    auto_row = fork_rows(env, PROGRAM)[-1]
    run_child(env, auto_row["id"])
    watch_id = auto_row["evidence"]["returns"][0]["watch"]
    with env.store.write("sb") as tx:
        tx.execute("UPDATE sb_watches SET state='closed' WHERE id=?", (watch_id,))
    with pytest.raises(SystemExit, match="no live arm"):
        conductor_fork_return.resolve_return_action(str(auto_row["id"]))

    # Cancelled manual action MUST stay refused even if its return_fork phase still says armed
    rid3, lane2_3 = _deliver_lane2(env, "ses_mr3", base_session=CON, monkeypatch=monkeypatch, at=T0 + 200)
    conducting["host"].record["last_input_uuid"] = lane2_3["input_id"]
    # Complete auto_row first so the new manual action becomes head
    env.F._merge(env.store, auto_row["id"], phase="settled")
    with env.store.write("sb") as tx:
        tx.execute("UPDATE sb_actions SET state='done' WHERE id=?", (auto_row["id"],))
    started3 = fork(conducting, RET)
    row3 = fork_rows(env, PROGRAM)[-1]
    run_child(env, row3["id"])
    env.native.fails(started3.eid)
    run_child(env, row3["id"])
    with env.store.write("sb") as tx:
        tx.execute("UPDATE sb_actions SET state='cancelled' WHERE id=?", (row3["id"],))
    with pytest.raises(SystemExit, match="the arm is cancelled"):
        conductor_fork_return.resolve_return_action(str(row3["id"]))


# ---------------------------------------------------------------- item 2: Antigravity and OpenCode manual doors


def test_adopted_antigravity_manual_self_call_transfers_and_non_adopted_stays_unchanged(file_env, monkeypatch):
    """Item 2 (Antigravity): an adopted Neon Conductor's `fork --self` transfers the wake's episodes into the serial
    fork_return lane, waits for its turn, forks through the manual native branch with the common page prompt, settles
    one U1 page and joins repeated calls; non-adopted or no-delivery calls keep today's §9.6 fork unchanged."""
    env = file_env
    rid, lane2 = _deliver_lane2(env, "ses_agy1", base_session=AGY_CON, monkeypatch=monkeypatch)

    record = {
        "execution_id": AGY_CON, "host_uuid": AGY_CON[4:], "native_session_id": "native-agy-1",
        "role": "conductor", "model": "gemini-4-neon", "effort": "xhigh", "agent": "conductor-neon-xhigh",
        "generation": 1, "program": PROGRAM, "context_target": 0.90, "last_input_uuid": lane2["input_id"],
        "labels": {"kind": "conductor", "standing_role": "conductor", "program_core": "PROGRM", "registry_n": 7,
                   "prompt_manifest": "m-1", "native_context_reference": "ref-1"},
    }
    fake_host = SimpleNamespace(health={"antigravity_interface": 1, "antigravity_native_fork": 1,
                                        "antigravity_operations": ["fork", "select", "turn_reply"]})
    forked, delivered = [], []

    async def fake_current_conductor(program, **kw):
        return (AGY_CON, 7)

    monkeypatch.setattr(oc_agy, "connect", lambda *a, **k: fake_host)
    monkeypatch.setattr(oc_agy, "state", lambda host, eid: dict(record) if eid == AGY_CON else None)
    monkeypatch.setattr(oc_agy, "context_of", lambda host, eid, rec=None: {"ok": True,
                                                                           "advisory": {"fraction_used": 0.50}})
    monkeypatch.setattr(oc_agy, "call", lambda host, op, **kw: {"rows": []} if op == "select" else None)
    monkeypatch.setattr(oc_agy, "fork", lambda host, source, **kw: forked.append({"source": source, **kw})
                        or {"execution_id": "agy-" + kw["host_uuid"]})
    monkeypatch.setattr(oc_agy, "wait_ready", lambda host, eid: {"generation": 1, "ready": True})
    monkeypatch.setattr(oc_agy, "deliver", lambda host, eid, gen, text, mid, stamp=None, **kw:
                        delivered.append({"eid": eid, "gen": gen, "prompt": text, "mid": mid, "stamp": stamp})
                        or {"completed": True, "message_uuid": mid, "original": text, "submitted": text})
    monkeypatch.setattr(oc_common, "current_conductor", fake_current_conductor)
    monkeypatch.setattr(oc_seat, "root_is_quick", lambda p: False)
    monkeypatch.setattr(oc_seat, "stamp_sender", lambda: (AGY_CON, "conductor"))

    agy_env = {"AGY_CONTEXT_EXECUTION_ID": AGY_CON, "AGY_CONTEXT_BINDING": "agy-secret-binding",
               "AGY_CONTEXT_HOST_SOCKET": "/nonexistent/host.sock"}

    pauses = []
    monkeypatch.setattr(oc_seat, "_turn_pause",
                        lambda s: pauses.append(s) or run_child(env, fork_rows(env, PROGRAM)[-1]["id"]))
    started = oc_seat.start_conductor_fork(returns=[RET], note=None, variant="xhigh", environ=agy_env)

    row, = fork_rows(env, PROGRAM)
    ev = row["evidence"]
    assert pauses and ev["entry"] == "manual" and [r["return_id"] for r in ev["returns"]] == [rid]
    assert ev["adoption"]["policy"] == {"return_loop": "adopted"}
    assert ev["delivery"] == {"session": AGY_CON, "input_id": lane2["input_id"]}
    assert ev["manual_proof"]["variant"] == "xhigh"
    assert "agy-secret-binding" not in json.dumps(ev)                 # binding never persisted
    assert len(forked) == 1 and forked[0]["fork_self_binding"] == "agy-secret-binding"
    assert forked[0]["effort"] == "xhigh" and forked[0]["labels"]["fork_point"] == "call"
    assert forked[0]["labels"]["result_required"] == "false"
    assert forked[0]["labels"]["prompt_manifest"] == "m-1" and forked[0]["labels"]["native_context_reference"] == "ref-1"
    assert len(delivered) == 1 and "CONDUCTOR PAGE" in delivered[0]["prompt"] and ev["packet"] in delivered[0]["prompt"]
    assert ev["manual_launch"]["native_id"] == started.eid == "agy-" + forked[0]["host_uuid"]
    assert ev["manual_launch"]["state"] == "launched" and episode_of(env, rid)["owner"] == {"action": row["id"]}

    # Engine chain carries the Antigravity fork's one page through U1 once
    run = run_block(program=PROGRAM, producer={"kind": "fork", "session": started.eid, "conductor_number": 7,
                                               "base_session": AGY_CON})
    env.notes["[ap:AGYPG]"] = fork_page(row["id"], returns=[rid], run=run)
    env.native.lands(started.eid, "[ap:AGYPG]")
    run_child(env, row["id"])
    done = return_actions._row(env.store, row["id"], by_id=True)
    assert done["state"] == "done" and env.ops == ["[ap:AGYPG]"]
    value = episode_of(env, rid)["observation"]["value"]
    assert value["handler"] == "fork" and value["fork_session"] == started.eid
    assert value["input_id"] == lane2["input_id"] and value["base_session"] == AGY_CON

    # Repeated call joins the same action and launches nothing
    again = oc_seat.start_conductor_fork(returns=[RET], note=None, environ=agy_env)
    assert again.eid == started.eid and len(forked) == 1 and len(fork_rows(env, PROGRAM)) == 1

    # Non-adopted program -> today's §9.6 fork unchanged, no new action, no _turn_pause
    rid2, lane2_2 = _deliver_lane2(env, "ses_agy2", base_session=AGY_CON, monkeypatch=monkeypatch, at=T0 + 120)
    record["last_input_uuid"] = lane2_2["input_id"]
    monkeypatch.setattr(return_lanes, "POLICY_READER", lambda program: {"conductor_fork": "heavy"})
    monkeypatch.setattr(oc_seat, "_turn_pause", lambda _s: pytest.fail("unadopted Antigravity waited on engine"))
    oc_seat.start_conductor_fork(returns=[RET], note=None, environ=agy_env)
    assert "copied just after the call that started you" in delivered[-1]["prompt"]
    assert len(fork_rows(env, PROGRAM)) == 1

    # Adopted program, but wake delivered no return -> today's §9.6 fork unchanged
    monkeypatch.setattr(return_lanes, "POLICY_READER", lambda program: {"return_loop": "adopted"})
    record["last_input_uuid"] = str(uuid.uuid4())
    oc_seat.start_conductor_fork(returns=[RET], note=None, environ=agy_env)
    assert "copied just after the call that started you" in delivered[-1]["prompt"]
    assert len(fork_rows(env, PROGRAM)) == 1


def test_adopted_opencode_manual_self_call_transfers_and_non_adopted_stays_unchanged(oc_conducting, file_env,
                                                                                     monkeypatch):
    """Item 2 (OpenCode): an adopted OpenCode Conductor's `fork --self` transfers the current wake's delivered episodes
    (from the user message strictly preceding the call's assistant entry, never a later user message) into the same
    serial lane and launches attempt 1 at its turn with the common page prompt; non-adopted or no-delivery calls keep
    today's §9.6 fork unchanged."""
    env = file_env
    rid, lane2 = _deliver_lane2(env, "ses_oc1", base_session=OC_ME, monkeypatch=monkeypatch)

    # Newest-first history: a newer user message arrived after ENTRY, so the wake input must still be lane2["input_id"].
    history = [
        {"id": "msg_later_unrelated", "type": "user"},
        {"id": OC_NEXT, "type": "assistant"},
        {"id": ENTRY, "type": "assistant"},
        {"id": lane2["input_id"], "type": "user"},
        {"id": "msg_older_wake", "type": "user"},
    ]
    monkeypatch.setattr(oc_manager_fork, "oc_recent_messages", lambda sid, n=20: list(history))
    monkeypatch.setattr(oc_manager_fork, "oc_messages", lambda sid: list(reversed(history)))

    oc_env = {"OPENCODE_SESSION_ID": OC_ME}
    pauses = []
    monkeypatch.setattr(oc_seat, "_turn_pause",
                        lambda s: pauses.append(s) or run_child(env, fork_rows(env, PROGRAM)[-1]["id"]))
    started = oc_seat.start_conductor_fork(returns=[RET], note=None, variant="max", environ=oc_env)

    row, = fork_rows(env, PROGRAM)
    ev = row["evidence"]
    assert pauses and ev["entry"] == "manual" and [r["return_id"] for r in ev["returns"]] == [rid]
    assert ev["adoption"]["policy"] == {"return_loop": "adopted"}
    assert ev["delivery"] == {"session": OC_ME, "input_id": lane2["input_id"]}
    assert ev["manual_proof"]["call"] == CALL and ev["manual_proof"]["variant"] == "max"
    assert len(oc_conducting["forks"]) == 1 and oc_conducting["forks"][0]["before"] == OC_NEXT
    assert oc_conducting["forks"][0]["metadata"]["fork_point"] == "call"
    assert oc_conducting["forks"][0]["metadata"]["fork_call"] == CALL
    assert oc_conducting["models"] == [(OC_NEW, {**oc_conducting["session"]["model"], "variant": "max"})]
    assert len(oc_conducting["sends"]) == 1
    assert "CONDUCTOR PAGE" in oc_conducting["sends"][0]["prompt"] and ev["packet"] in oc_conducting["sends"][0]["prompt"]
    assert ev["manual_launch"]["native_id"] == started.eid == OC_NEW
    assert ev["manual_launch"]["state"] == "launched" and episode_of(env, rid)["owner"] == {"action": row["id"]}

    # Engine chain carries the OpenCode fork's one page through U1 once
    run = run_block(program=PROGRAM, producer={"kind": "fork", "session": OC_NEW, "conductor_number": 7,
                                               "base_session": OC_ME})
    env.notes["[ap:OCPG]"] = fork_page(row["id"], returns=[rid], run=run)
    env.native.lands(OC_NEW, "[ap:OCPG]")
    run_child(env, row["id"])
    done = return_actions._row(env.store, row["id"], by_id=True)
    assert done["state"] == "done" and env.ops == ["[ap:OCPG]"]
    value = episode_of(env, rid)["observation"]["value"]
    assert value["handler"] == "fork" and value["fork_session"] == OC_NEW
    assert value["input_id"] == lane2["input_id"] and value["base_session"] == OC_ME

    # Repeated call joins the same action and launches nothing
    again = oc_seat.start_conductor_fork(returns=[RET], note=None, environ=oc_env)
    assert again.eid == OC_NEW and len(oc_conducting["forks"]) == 1 and len(fork_rows(env, PROGRAM)) == 1

    # Non-adopted program -> today's §9.6 fork unchanged, no new action, no _turn_pause
    rid2, lane2_2 = _deliver_lane2(env, "ses_oc2", base_session=OC_ME, monkeypatch=monkeypatch, at=T0 + 120)
    history[:] = [{"id": OC_NEXT, "type": "assistant"}, {"id": ENTRY, "type": "assistant"},
                  {"id": lane2_2["input_id"], "type": "user"}]
    oc_conducting["proof"] = (ENTRY, "toolu_oc_unadopted", True, OC_NEXT)
    monkeypatch.setattr(return_lanes, "POLICY_READER", lambda program: {"conductor_fork": "heavy"})
    monkeypatch.setattr(oc_seat, "_turn_pause", lambda _s: pytest.fail("unadopted OpenCode waited on engine"))
    oc_seat.start_conductor_fork(returns=[RET], note=None, environ=oc_env)
    assert "copied just after the call that started you" in oc_conducting["sends"][-1]["prompt"]
    assert len(fork_rows(env, PROGRAM)) == 1

    # Adopted program, but wake user message delivered no return -> today's §9.6 fork unchanged
    monkeypatch.setattr(return_lanes, "POLICY_READER", lambda program: {"return_loop": "adopted"})
    history[:] = [{"id": OC_NEXT, "type": "assistant"}, {"id": ENTRY, "type": "assistant"},
                  {"id": "msg_other_wake", "type": "user"}]
    oc_conducting["proof"] = (ENTRY, "toolu_oc_nodelivery", True, OC_NEXT)
    oc_seat.start_conductor_fork(returns=[RET], note=None, environ=oc_env)
    assert "copied just after the call that started you" in oc_conducting["sends"][-1]["prompt"]
    assert len(fork_rows(env, PROGRAM)) == 1


def test_adopted_antigravity_manual_retry_goes_to_antigravity_not_opencode(file_env, monkeypatch, tmp_path):
    """Added scope ([ap:1QNP8C]): an adopted Antigravity manual action whose attempt 1 fails retries attempt 2 through
    conductor_forks._base_facts (agy- branch) and oc_seat.start_return_conductor_fork (agy- branch using existing
    oc_agy.fork with fork_self_binding=None), never misrouting to OpenCode."""
    env = file_env
    monkeypatch.setenv("OC_CONDUCTOR_FORK_RETURN_DIR", str(tmp_path / "receipts"))
    rid, lane2 = _deliver_lane2(env, "ses_agy_retry", base_session=AGY_CON, monkeypatch=monkeypatch)
    assert _watch_state_of(env, rid) == "closed"

    record = {
        "execution_id": AGY_CON, "host_uuid": AGY_CON[4:], "native_session_id": "native-agy-retry",
        "role": "conductor", "model": "gemini-4-neon", "effort": "xhigh", "agent": "conductor-neon-xhigh",
        "generation": 2, "program": PROGRAM, "context_target": 0.90, "last_input_uuid": lane2["input_id"],
        "owner": "owned", "durability": "verified", "setup_complete": True, "choices": {"verified": True},
        "state": "ready", "own_turn": "idle", "active_response": None, "pending_inputs": [],
        "wake_pending": False, "fully_idle": True, "tasks": {"coverage": "complete", "items": []},
        "final_response": "settled",
        "labels": {"kind": "conductor", "standing_role": "conductor", "program_core": "PROGRM", "registry_n": 7,
                   "prompt_manifest": "m-r", "native_context_reference": "ref-r"},
    }
    fake_host = SimpleNamespace(health={"antigravity_interface": 1, "antigravity_native_fork": 1,
                                        "antigravity_operations": ["fork", "select", "turn_reply"]})
    forked, delivered, created_records = [], [], {}

    async def fake_current_conductor(program, **kw):
        return (AGY_CON, 7)

    def fake_state(host, eid):
        if eid == AGY_CON:
            return dict(record)
        return created_records.get(eid)

    def fake_fork(host, source, **kw):
        eid = "agy-" + kw["host_uuid"]
        forked.append({"source": source, **kw})
        rec = {"execution_id": eid, "forked_from": source, "labels": dict(kw.get("labels") or {})}
        created_records[eid] = rec
        return rec

    monkeypatch.setattr(oc_agy, "connect", lambda *a, **k: fake_host)
    monkeypatch.setattr(oc_agy, "state", fake_state)
    monkeypatch.setattr(oc_agy, "context_of", lambda host, eid, rec=None: {"ok": True,
                                                                           "advisory": {"fraction_used": 0.40}})
    monkeypatch.setattr(oc_agy, "call", lambda host, op, **kw:
                        {"rows": list(created_records.values())} if op == "select" else None)
    monkeypatch.setattr(oc_agy, "fork", fake_fork)
    monkeypatch.setattr(oc_agy, "wait_ready", lambda host, eid: {"generation": 1, "ready": True})
    monkeypatch.setattr(oc_agy, "deliver", lambda host, eid, gen, text, mid, stamp=None, **kw:
                        delivered.append({"eid": eid, "gen": gen, "prompt": text, "mid": mid, "stamp": stamp})
                        or {"completed": True, "message_uuid": mid, "original": text, "submitted": text})
    monkeypatch.setattr(oc_common, "current_conductor", fake_current_conductor)
    monkeypatch.setattr(oc_seat, "root_is_quick", lambda p: False)
    monkeypatch.setattr(oc_seat, "stamp_sender", lambda: (AGY_CON, "conductor"))
    monkeypatch.setattr(oc_manager_fork, "start_conductor_return",
                        lambda **kw: pytest.fail("Antigravity retry misrouted to OpenCode"))
    import oc_client
    monkeypatch.setattr(oc_client, "oc_recent_messages",
                        lambda *a, **k: pytest.fail("Antigravity _base_facts queried OpenCode"))
    monkeypatch.setattr(env.F, "BASE_FACTS", None)                    # exercise real agy- branch of _base_facts
    monkeypatch.setattr(env.F, "LAUNCH", None)                        # exercise real start_return_conductor_fork

    agy_env = {"AGY_CONTEXT_EXECUTION_ID": AGY_CON, "AGY_CONTEXT_BINDING": "agy-secret-binding",
               "AGY_CONTEXT_HOST_SOCKET": "/nonexistent/host.sock"}
    monkeypatch.setattr(oc_seat, "_turn_pause", lambda _s: run_child(env, fork_rows(env, PROGRAM)[-1]["id"]))
    attempt1 = oc_seat.start_conductor_fork(returns=[RET], note=None, environ=agy_env)
    row, = fork_rows(env, PROGRAM)
    run_child(env, row["id"])                                         # manual attempt 1 -> running
    assert len(forked) == 1 and forked[0]["fork_self_binding"] == "agy-secret-binding"

    # Attempt 1 fails -> busy base leaves attempt 2 pending without launching or spending retry
    record["own_turn"] = "running"
    env.native.fails(attempt1.eid)
    run_child(env, row["id"])
    assert len(forked) == 1
    ev_pending = return_actions._row(env.store, row["id"], by_id=True)["evidence"]
    assert ev_pending["phase"] == "launch" and ev_pending["attempt"] == 2
    assert ev_pending["attempts"][1]["outcome"] is None

    # Base settles idle -> attempt 2 launches via start_return_conductor_fork (agy-) with fork_self_binding=None
    record["own_turn"] = "idle"
    run_child(env, row["id"])
    assert len(forked) == 2
    retry_call = forked[-1]
    assert retry_call["source"] == AGY_CON and retry_call.get("fork_self_binding") is None
    assert retry_call["labels"]["fork_point"] == "return"
    assert retry_call["labels"]["fork_action"] == str(row["id"]) and retry_call["labels"]["fork_attempt"] == 2
    assert retry_call["labels"]["result_required"] == "false"
    assert retry_call["labels"]["launcher"] == "oc_seat.fork_return_conductor"
    retry_eid = "agy-" + retry_call["host_uuid"]
    assert attempt1.eid in delivered[-1]["prompt"] and "CONDUCTOR PAGE" in delivered[-1]["prompt"]

    # Replay adopts the same Antigravity retry fork, never creates another
    adopted = oc_seat.start_return_conductor_fork(str(row["id"]))
    assert adopted["execution_id"] == retry_eid and adopted["adopted"] is True and adopted["backend"] == "antigravity"
    assert len(forked) == 2

    # Attempt 2 writes a valid page -> U1 executes once, episode settles to retry_eid
    run = run_block(program=PROGRAM, producer={"kind": "fork", "session": retry_eid, "conductor_number": 7,
                                               "base_session": AGY_CON})
    env.notes["[ap:AGYRT]"] = fork_page(row["id"], attempt=2, returns=[rid], run=run)
    env.native.lands(retry_eid, "[ap:AGYRT]")
    run_child(env, row["id"])
    done = return_actions._row(env.store, row["id"], by_id=True)
    assert done["state"] == "done" and env.ops == ["[ap:AGYRT]"]
    assert episode_of(env, rid)["observation"]["value"]["fork_session"] == retry_eid


def test_adopted_opencode_manual_retry_goes_to_opencode(oc_conducting, file_env, monkeypatch):
    """End-to-end OpenCode manual retry: failed attempt 1 arms via _base_facts(ses_) and retries attempt 2 through
    real resolve_return_action -> start_return_conductor_fork -> oc_manager_fork.start_conductor_return."""
    env = file_env
    rid, lane2 = _deliver_lane2(env, "ses_oc_retry", base_session=OC_ME, monkeypatch=monkeypatch)
    assert _watch_state_of(env, rid) == "closed"

    history = [
        {"id": OC_NEXT, "type": "assistant"},
        {"id": ENTRY, "type": "assistant"},
        {"id": lane2["input_id"], "type": "user"},
    ]
    monkeypatch.setattr(oc_manager_fork, "oc_recent_messages", lambda sid, n=20: list(history[:n]))
    monkeypatch.setattr(oc_manager_fork, "oc_messages", lambda sid: list(reversed(history)))
    import oc_client
    monkeypatch.setattr(oc_client, "oc_recent_messages", lambda sid, n=20: list(history[:n]))

    real_get = oc_conducting["api"].get
    retry_sid = "ses_oc_retry_attempt2"
    fork_ids = iter([OC_NEW, retry_sid])
    import oc_pack
    orig_fork = oc_pack.fork_session

    def multi_fork(source, title, metadata=None, before=None):
        orig_fork(source, title, metadata=metadata, before=before)
        return next(fork_ids)

    monkeypatch.setattr(oc_pack, "fork_session", multi_fork)

    def fake_get(path, timeout=60):
        if path == f"/api/session/{retry_sid}":
            row = fork_rows(env, PROGRAM)[-1]
            return {"id": retry_sid, "fork": {"sessionID": OC_ME},
                    "metadata": {"kind": "fork", "fork_source": "conductor", "fork_action": str(row["id"]),
                                 "fork_attempt": 2, "fork_creation_key": row["evidence"]["attempts"][1]["candidate"]}}
        return real_get(path, timeout)

    monkeypatch.setattr(oc_manager_fork, "oc_get", fake_get)
    monkeypatch.setattr(env.F, "BASE_FACTS", None)
    monkeypatch.setattr(env.F, "LAUNCH", None)

    monkeypatch.setattr(oc_seat, "_turn_pause", lambda _s: run_child(env, fork_rows(env, PROGRAM)[-1]["id"]))
    attempt1 = oc_seat.start_conductor_fork(returns=[RET], note=None, variant="max",
                                            environ={"OPENCODE_SESSION_ID": OC_ME})
    row, = fork_rows(env, PROGRAM)
    run_child(env, row["id"])                                         # manual attempt 1 -> running
    assert attempt1.eid == OC_NEW and len(oc_conducting["forks"]) == 1

    # Attempt 1 fails -> attempt 2 retries through real resolve_return_action -> start_conductor_return
    env.native.fails(OC_NEW)
    run_child(env, row["id"])
    assert len(oc_conducting["forks"]) == 2
    retry_meta = oc_conducting["forks"][-1]["metadata"]
    assert retry_meta["fork_point"] == "return" and retry_meta["fork_action"] == str(row["id"])
    assert retry_meta["fork_attempt"] == 2 and retry_meta["variant"] == "max"
    assert OC_NEW in oc_conducting["sends"][-1]["prompt"] and "CONDUCTOR PAGE" in oc_conducting["sends"][-1]["prompt"]

    # Attempt 2 writes a valid page -> U1 executes once, episode settles to retry_sid
    run = run_block(program=PROGRAM, producer={"kind": "fork", "session": retry_sid, "conductor_number": 7,
                                               "base_session": OC_ME})
    env.notes["[ap:OCRT]"] = fork_page(row["id"], attempt=2, returns=[rid], run=run)
    env.native.lands(retry_sid, "[ap:OCRT]")
    run_child(env, row["id"])
    done = return_actions._row(env.store, row["id"], by_id=True)
    assert done["state"] == "done" and env.ops == ["[ap:OCRT]"]
    assert episode_of(env, rid)["observation"]["value"]["fork_session"] == retry_sid


