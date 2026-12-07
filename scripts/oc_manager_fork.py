"""OpenCode's side of the one-call Manager fork, and of a Conductor's fork --self; oc_seat owns the prompts and bells.

The native shell binds OPENCODE_SESSION_ID. Its public Shell.Info pid identifies this
process tree, and the history tool's shellID proves the exact call, even for identical
titles launched together. Native history forks copy only settled assistant messages:
wait for the background shell's creating step to settle, then fork BEFORE its next
message. That includes this turn's reading and the call, never the Manager's next step.
A Conductor's door (start_conductor) shares every piece: the proof, the room, the start lock
and its one-call receipt, the native fork and its launch PATCH.
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
import json
import os
from pathlib import Path
import time
from urllib.parse import urlencode

from oc_client import (OpenCodeError, oc_get, oc_inbox, oc_messages, oc_recent_messages, oc_request,
                       oc_sessions, oc_status, model_ref_str)
import oc_fork_packet


def state_dir():
    return Path(os.environ.get("OC_MANAGER_FORK_DIR") or
                Path.home() / ".local/state/opencode-companion/manager-forks")


@contextmanager
def start_lock(manager):
    """One native start/claim transaction per Manager, shared across CLI checkouts.

    The tiny receipt closes OpenCode's fork-then-metadata gap: a lost POST reply must
    not make the same tool call allocate another session. No history or job text lives here.
    """
    import fcntl
    folder = state_dir()
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (manager + ".json")
    with (folder / (manager + ".lock")).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        claims = json.loads(path.read_text()) if path.exists() else {}

        def save():
            tmp = path.with_suffix(f".tmp{os.getpid()}")
            tmp.write_text(json.dumps(claims, sort_keys=True) + "\n")
            os.replace(tmp, path)
        yield claims, save


def pending_start(session, now=None):
    """An allocated native start, using the existing Claude unsent-start grace, never a permanent cap slot.

    A native fork has no own idle timestamp until it actually runs; a completed own turn
    also settles a launch marker whose final metadata PATCH was lost.
    """
    import oc_claude
    md, stamps = session.get("metadata") or {}, session.get("time") or {}
    if not md.get("fork_launch_pending"):
        return False
    created, idle = stamps.get("created"), stamps.get("idle")
    if isinstance(created, (int, float)) and isinstance(idle, (int, float)) and idle >= created:
        return False
    return not isinstance(created, (int, float)) or (time.time() if now is None else now) - created / 1000 < oc_claude.UNSENT_GRACE


def live_forks(manager, rows=None, *, status=None):
    """Busy, queued and allocated-but-unsent native forks of exactly this Manager."""
    import oc_backend
    try:
        rows = oc_sessions() if rows is None else rows
        if status is None:
            ok, status = oc_status()
            if not ok:
                raise oc_backend.SeatError("❓ OpenCode live-fork status is unknown. Nothing started.",
                                           oc_backend.EXIT_UNKNOWN)
        found = []
        for s in rows:
            md = s.get("metadata") or {}
            if (md.get("forked_from") or (s.get("fork") or {}).get("sessionID")) != manager:
                continue
            if native_live(s, status):
                found.append(s)
        return found
    except (OpenCodeError, OSError) as e:
        raise oc_backend.SeatError(f"❓ OpenCode live-fork inventory could not be read ({e}). Nothing started.",
                                   oc_backend.EXIT_UNKNOWN) from None


def native_live(session, status) -> bool:
    """A native fork still running: busy or queued in OpenCode's status, allocated and unsent (pending_start), or with
    input waiting in its inbox. live_forks' rule, and oc_seat forks' for an OpenCode Conductor fork."""
    return bool(session["id"] in status or pending_start(session) or oc_inbox(session["id"]))


def as_row(session) -> dict:
    """A native session in the Claude row shape oc_seat's Conductor-fork lines read (execution_id, forked_from, labels =
    its metadata, first_launched_at in seconds), so the beside and forks lines keep one wording on both runtimes."""
    md = session.get("metadata") if isinstance(session.get("metadata"), dict) else {}
    created = (session.get("time") or {}).get("created")
    return {"execution_id": session.get("id"), "forked_from": md.get("forked_from"), "labels": md,
            "first_launched_at": created / 1000 if isinstance(created, (int, float)) else None}


def program_forks(core, rows=None, *, status=None) -> list[dict]:
    """A program's Conductor forks on OpenCode (metadata fork_source conductor, program_core `core`), each as_row with
    `live` (native_live), for `oc_seat forks`. OpenCode errors propagate; an unreadable status is SeatError (5)."""
    import oc_backend
    rows = oc_sessions() if rows is None else rows
    if status is None:
        ok, status = oc_status()
        if not ok:
            raise oc_backend.SeatError("❓ OpenCode session status is unknown", oc_backend.EXIT_UNKNOWN)
    return [{**as_row(s), "live": native_live(s, status)} for s in rows
            if (s.get("metadata") or {}).get("fork_source") == "conductor"
            and (s.get("metadata") or {}).get("program_core") == core]


def own_shell(session, *, pid=None):
    """Find the native shell whose kernel pid is our ancestor, not a title/time guess."""
    import oc_doorbell
    ancestors = set()
    pid = os.getpid() if pid is None else pid
    while pid and pid > 1:
        ancestors.add(pid)
        pid = oc_doorbell._parent(pid)
    directory = (session.get("location") or {}).get("directory")
    query = "?" + urlencode({"location[directory]": directory}) if directory else ""
    shells = oc_get("/api/shell" + query, timeout=20)
    return next((s for s in shells if s.get("pid") in ancestors and
                 (s.get("metadata") or {}).get("sessionID") == session["id"]), None)


# @beacon[
#   id=oc-manager-fork@call_proof,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Proves the calling OpenCode shell by session-bound native pid and exact shellID in its assistant history; exact title/kind shell words, or a door's (oc_seat.ForkCallDoor: a Conductor's fork --self with exactly its --return/--note words) refused in that door's words; waits for the creating background step and its next message then returns that exclusive native fork boundary. No transcript reconstruction or source mutation.,
# ]
def call_proof(session, title, *, forklift=False, budget=120, clock=time.monotonic, sleep=time.sleep, seat=None,
               door=None):
    """(creating message id, tool id, background, exclusive next-message boundary).

    OpenCode's background shell returns immediately; only the script continues to wait.
    A foreground shell cannot settle while it waits here, so it copies the completed
    current-turn history before its own step and explains that boundary in the prompt.
    `door` (oc_seat.ForkCallDoor; a Conductor's: oc_seat.conductor_fork_door) proves another door's call by its own
    shell words and refuses in its own words; None is the Manager's --fork-self title/kind rule, unchanged.
    """
    if seat is None:
        import oc_seat as seat
    oc_seat = seat
    if door is None:
        def refuse(why):
            return oc_seat.fork_call_refusal(why, forklift=forklift)

        def matches(words):
            return ("--fork-self" in words and ("--forklift" in words) == forklift and
                    (f"--title={title}" in words or any(a == "--title" and b == title for a, b in zip(words, words[1:]))))
        wanted = "--fork-self and exactly this title and kind"
    else:
        refuse, matches, wanted = door.refuse, door.matches, door.wanted
    shell = own_shell(session)
    if not shell:
        raise refuse("the calling OpenCode shell is not in this session's native process tree")
    words = oc_seat._shell_words(shell.get("command") or "")
    if not (words and matches(words)):
        raise refuse(f"the calling shell does not hold {wanted}")
    deadline = clock() + budget
    while True:
        # The shellID join is exact; history paging cannot confuse an older same-title call.
        messages = list(reversed(oc_recent_messages(session["id"], 20)))
        if len(messages) == 20 and not any(
                ((c.get("state") or {}).get("metadata") or {}).get("shellID") == shell["id"]
                for m in messages for c in m.get("content") or [] if c.get("type") == "tool"):
            # A delayed/replayed same shell may be older than the cheap tail. Page the
            # complete session-scoped history rather than treating a window as absence.
            messages = oc_messages(session["id"])
        for i, m in enumerate(messages):
            if m.get("type") != "assistant":
                continue
            for c in m.get("content") or []:
                state = c.get("state") or {}
                if c.get("type") != "tool" or c.get("name") != "shell":
                    continue
                inputs = state.get("input") or {}
                native_id = (state.get("metadata") or {}).get("shellID")
                # While foreground, progress has not exposed shellID in stored history.
                foreground = (inputs.get("background") is not True and
                              state.get("status") == "running" and
                              inputs.get("command") == shell.get("command") and
                              abs((c.get("time") or {}).get("ran", 0) - shell["time"]["started"]) < 2000)
                if native_id != shell["id"] and not foreground:
                    continue
                if foreground:
                    return m["id"], c["id"], False, m["id"]
                if (m.get("time") or {}).get("completed") and i + 1 < len(messages):
                    return m["id"], c["id"], True, messages[i + 1]["id"]
        if clock() >= deadline:
            raise refuse("OpenCode has not settled this background call and its next history boundary")
        sleep(0.05)


def context_reading(session):
    """Same occupancy/window inputs and arithmetic as context-status.ts, no stale cumulative count."""
    from oc_common import catalog_window, context_profile
    messages = oc_get(f"/api/session/{session['id']}/context", timeout=20)
    messages = messages if isinstance(messages, list) else (messages or {}).get("messages") or []
    last, used = None, 0
    for m in reversed(messages):
        if m.get("type") != "assistant":
            continue
        t = m.get("tokens") or {}
        cache = t.get("cache") or {}
        n = sum(t.get(k) or 0 for k in ("input", "output", "reasoning")) + sum(cache.get(k) or 0 for k in ("read", "write"))
        if n > 0:
            last, used = m, n
            break
    model = (last or {}).get("model") or session.get("model") or {}
    window = (context_profile(model.get("id") or "").get("window") or
              catalog_window(model.get("providerID"), model.get("id")) or 1_000_000)
    return (used / window if last else None), used, window


# The native start transaction, one piece per step, shared by the Manager's door (start) and a Conductor's
# (start_conductor), all inside start_lock(base): one call, one fork; the fork between two receipts; its first input;
# its launch PATCH and the sent receipt.

def one_call(base, call, claims, rows):
    """One call makes one fork: this call's receipt (claims) or a fork on the server stamped with it (forked_from
    `base`, fork_call `call`) refuses, naming that fork. Raises SystemExit, Nothing started."""
    made = next((s["id"] for s in rows if (s.get("metadata") or {}).get("forked_from") == base and
                 (s.get("metadata") or {}).get("fork_call") == call), None)
    if call in claims or made:
        known = made or claims[call].get("id") or "outcome unknown (inspect this source/server)"
        raise SystemExit(f"❌ this call already made a fork: {known} (tool call {call}); one call makes one fork. Nothing started.")


def allocate(base, call, entry, title, metadata, before, claims, save):
    """The native fork between two receipts (starting, then allocated with its id): a lost reply keeps the call
    claimed as starting and is never replayed. Returns the fork's id."""
    from oc_pack import fork_session
    claims[call] = {"state": "starting", "entry": entry}
    save()
    try:
        sid = fork_session(base, title, metadata=metadata, before=before)
    except BaseException:
        print(f"⚠️ native fork outcome for {base}, tool call {call}, needs inspection before another attempt; "
              "the call's receipt is retained, never replayed.", flush=True)
        raise
    claims[call] = {"state": "allocated", "id": sid, "entry": entry}
    save()
    return sid


def send_first(sid, prompt, stamp):
    """The fork's first input; an uncertain outcome names the fork to inspect, never a replay. Returns its msg id."""
    from oc_pack import send
    try:
        return send(sid, prompt, stamp=stamp)
    except BaseException:
        print(f"⚠️ fork {sid} exists; its first-input outcome is uncertain. Inspect `oc.sh seat info {sid}`; "
              "never repeat the creating call.", flush=True)
        raise


def settle_start(sid, call, mid, metadata, claims, save, **extra):
    """After the first input: one metadata PATCH clears fork_launch_pending and stamps fork_prompt (and `extra`); its
    failure is one line, the fork being started. Then the call's receipt says sent."""
    # Pending input remains live through the inbox even before OpenCode marks the fork active.
    code, reply = oc_request("PATCH", f"/api/session/{sid}", {"metadata": {**metadata, "fork_launch_pending": False,
                                                                          "fork_prompt": mid, **extra}})
    if code >= 400:
        print(f"⚠️ fork {sid} is started; clearing its launch-pending stamp failed ({code}). Inspect this id.", flush=True)
    claims[call].update(state="sent", message=mid)
    save()


# @beacon[
#   id=oc-manager-fork@start,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=OpenCode Manager self-fork after authority calling-shell and context proofs; apply Dan's GPT-6.2 ruling to the inherited model before allocation and retain in-lock cap/claims plus Kimi admission across fork and send, through the transaction pieces a Conductor's door shares (one_call, allocate, send_first, settle_start). Preserve native model/location stamps result AP uncertain-input receipts and nonblocking held-back reads; no Claude-host dependency. Its metadata comes from engine.meta.vocab (every relationship key: fork_session merges the Manager's).,
# ]
def start(*, title, forklift=False, doorbell=None, variant=None, environ=None, seat=None, allow_high_context=False,
          row=None, allow_gpt62=False):
    """Start the Manager's native fork: the shared text, the `always` group and the held-back menu go out at once;
    the routing and launch groups are saved, with the fork's Launch doctrine, when their gather lands
    (ManagerFork.saver). `forklift` is the call's hint: today's labels and title, both groups in the first batch.
    Dan's model ruling checks the actual inherited model, with an explicit replay override when supplied."""
    import oc_running
    if seat is None:
        import oc_seat as seat
    oc_seat = seat  # CLI __main__ owns the --session override; never import a second copy of its state.
    from oc_pack import set_model
    env = os.environ if environ is None else environ
    me = env.get("OPENCODE_SESSION_ID") or ""
    session = oc_get(f"/api/session/{me}", timeout=20)
    if not oc_running.is_manager_session(session):
        raise SystemExit(f"❌ --fork-self works only from an OpenCode Manager: {me} is not a Manager conversation. "
                         "A fork never forks; start a fresh quick worker instead. Nothing started.")
    pending = oc_fork_packet.begin()   # every group; only `always` goes into the first message
    entry, call, background, before = call_proof(session, title, forklift=forklift, seat=oc_seat)
    used, tokens, window = context_reading(session)
    oc_seat.check_fork_room(used, allow_high_context=allow_high_context,
                            instead="use a fresh quick worker with the context in its socket")
    if used is None:
        print("⚠️ the Manager's context reading is unknown (no measured model call); forking anyway", flush=True)
    model = dict(session.get("model") or {})
    if variant:
        model["variant"] = variant
    import gpt62_launch_guard
    gpt62_launch_guard.check_launch(model, agent=session.get("agent"), allow_gpt62=allow_gpt62, environ=env)
    from oc_common import context_profile, profile_target
    number = oc_seat.manager_session()
    kind = "🚜 forklift" if forklift else "⚡ quick fork worker"
    from engine.meta import vocab
    # Every launch-stamp and relationship key (vocab: None where unknown): fork_session merges the Manager's metadata.
    metadata = vocab.opencode(
        vocab.Start("fork", oc_seat.manager_fork_stamp(forklift=forklift, row=row), quick=True, forked_from=me,
                    fork_source="manager", fork_point="call", fork_entry=entry, fork_call=call,
                    fork_mode="background" if background else "foreground", forklift=True if forklift else None,
                    manager_session=number),
        composer="manager", fork_launch_pending=True, model_ref=model_ref_str(model),
        variant=model.get("variant") or "",
        context_target=profile_target(context_profile(model.get("id") or ""), window, worker=True))
    with start_lock(me) as (claims, save):
        rows = oc_sessions()
        one_call(me, call, claims, rows)
        live = live_forks(me, rows)
        if len(live) >= oc_seat.MAX_LIVE_MANAGER_FORKS:
            raise SystemExit(f"❌ {len(live)} forks of this Manager are still live (at most {oc_seat.MAX_LIVE_MANAGER_FORKS}):\n" +
                             "\n".join(f"   {s['id']} · {s.get('title') or ''}" for s in live) +
                             "\n   Wait for one, or use a fresh quick worker. Nothing started.")
        import oc_kimi_seats
        with oc_kimi_seats.launch_gate(model, agent=session.get("agent"), variant=model.get("variant")):
            sid = allocate(me, call, entry, f"Manager-Session-{number} ▸ {kind} · {title}", metadata, before,
                           claims, save)
            receipt = oc_seat.fork_receipt(title=title, sid=sid, forklift=forklift, session=number)  # the fork exists
            print(f"{'🚜 FORKLIFT' if forklift else '🍴 QUICK FORK WORKER'} {sid} · fork of {me} "
                  f"(Manager-Session-{number}) · {model_ref_str(model)} · OpenCode · {title}"
                  + (f" · {'receipt' if forklift else 'result'} {receipt}" if receipt else ""), flush=True)
            if variant:
                set_model(sid, model)
            bell = ("none" if doorbell == "none" else "foreground" if not background else
                    doorbell or oc_seat.DEFAULT_FORK_DOORBELL)
            saver = oc_fork_packet.save_when_ready(pending, sid, {oc_fork_packet.LAUNCH_DOCTRINE: oc_seat.launch_doctrine(
                sid=sid, session=number, title=title, forklift=forklift, bell=bell, runtime="opencode")})
            pkt = oc_fork_packet.gather("always")
            prompt = oc_seat.manager_fork_prompt(sid=sid, manager=me, session=number, model=model_ref_str(model),
                        effort=model.get("variant") or "default", cwd=session["location"]["directory"], title=title,
                        tool_use_id=call, forklift=forklift, bell=bell, runtime="opencode", receipt=receipt)
            if not background:
                prompt += (" OpenCode copied the completed history of this current turn before the creating foreground "
                           "step (the still-running shell itself is omitted); the creating call is identified above.")
            prompt = oc_seat.fork_first_message(prompt, pkt, sid)
            mid = send_first(sid, prompt, oc_seat.send_stamp_for("launch", leg=1))
            settle_start(sid, call, mid, metadata, claims, save, fork_packet=pkt.label,
                         **({"result": receipt} if receipt else {}))
    print(f"   first message {mid} · context {tokens:,}/{window:,} · boundary before {before}", flush=True)
    return oc_seat.ManagerFork(sid, call, background, saver)


def _first_line(e) -> str:
    return (str(e) or type(e).__name__).splitlines()[0][:160]


def _wake_input_id(me: str, entry: str) -> str | None:
    """The OpenCode user message id that woke the turn holding assistant message ``entry`` (never a later user
    message queued or delivered after ``entry``)."""
    messages = list(reversed(oc_recent_messages(me, 20)))
    idx = next((i for i, m in enumerate(messages) if m.get("id") == entry), None)
    if idx is None or not any(m.get("type") == "user" for m in messages[:idx]):
        if len(messages) == 20 or idx is None:
            messages = oc_messages(me)
            idx = next((i for i, m in enumerate(messages) if m.get("id") == entry), None)
    if idx is None:
        return None
    return next((m.get("id") for m in reversed(messages[:idx])
                 if m.get("type") == "user" and m.get("id")), None)


# @beacon[
#   id=oc-manager-fork@start_conductor,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=An OpenCode Conductor's genuine current-turn self-fork: preserve registry, shellID proof, room and model admission. Adopted delivered returns transfer through the Switchboard verb and wait for their serial action's turn; the existing native transaction launches attempt 1 with the common packet and submits its launch receipts through that verb. Return the engine action to suppress a second caller-owned completion wait. With no transfer, retain the ordinary manual fork unchanged.,
# ]
def start_conductor(*, returns, note, variant=None, allow_high_context=False, environ=None, seat=None):
    """Fork the calling OpenCode Conductor where it stands (oc_seat fork --self). The caller (OPENCODE_SESSION_ID) must
    be a top-level session labelled `kind: conductor` (legacy: agent conductor, no kind), not a fork, carrying program
    and conductor_n, and the live Conductor its program's registry binds (oc_seat.current_conductor). The fork keeps
    its base's agent, model, level (--variant changes only the level), location and cache; its metadata is §9.4's
    (fork_source conductor, conductor_sid/conductor_id/forked_from the base, R9's returns string, launcher
    oc_seat.fork_self_conductor, row CONDUCTOR.fork) over the copied Conductor keys, with launched_by, quick_program and
    manager_session cleared. No socket, cap, fork packet or result AP; no Workflowy write but the reads of the registry
    and the root's policy. Returns oc_seat.ConductorFork with its engine action on an acknowledged adopted transfer.
    Raises SystemExit (Nothing started before the fork exists)."""
    import oc_running
    if seat is None:
        import oc_seat as seat
    oc_seat = seat  # CLI __main__ owns its module state; never import a second copy of it.
    from oc_pack import set_model
    refuse = oc_seat.conductor_fork_refusal
    env = os.environ if environ is None else environ
    me = env.get("OPENCODE_SESSION_ID") or ""
    try:
        session = oc_get(f"/api/session/{me}", timeout=20) if me else None
    except (OpenCodeError, OSError) as e:
        raise refuse(f"the calling OpenCode session {me} could not be read ({_first_line(e)})") from None
    if not isinstance(session, dict):
        raise refuse(f"the calling OpenCode session {me or '(no OPENCODE_SESSION_ID)'} could not be read")
    md = session.get("metadata") if isinstance(session.get("metadata"), dict) else {}
    # The label first: a Conductor fork keeps its base's agent `conductor`.
    if md.get("kind") == "fork" or md.get("forked_from") or (session.get("fork") or {}).get("sessionID"):
        why = f"{me} is a fork, and a fork never forks: write the in_flight rows and the next_step; the base runs them"
    elif oc_running.is_manager_session(session):
        why = (f"{me} is a Manager session; a Manager forks itself with `oc.sh seat quick --fork-self --title "
               "\"‹what›\"`")
    elif session.get("parentID"):
        why = f"{me} is a native sub-session of {session['parentID']}; a subagent's call never forks its Conductor"
    elif not (md.get("kind") == "conductor" or (session.get("agent") == "conductor" and not md.get("kind"))):
        why = (f"{me} is a {md.get('kind') or session.get('agent') or 'unlabelled'} session; a worker or lead seat "
               "starts helpers with `oc.sh seat quick … --parent-seat` and its own id")
    else:
        why = None
    if why:
        raise SystemExit(f"❌ fork --self is a Conductor's own: {why}. Nothing started.")
    core, n = oc_seat.ap_core(str(md.get("program") or "")), md.get("conductor_n")
    if not (core and type(n) is int and 1 <= n <= 999):
        raise refuse(f"{me}'s metadata carries no program and conductor_n")
    program = f"[ap:{core}]"
    try:
        bound = asyncio.run(oc_seat.current_conductor(program))
    except Exception as e:  # noqa: BLE001 — an unreadable registry proves nothing
        raise refuse(f"the registry of {program} could not be read ({_first_line(e)})") from None
    if not bound or bound[0] != me:
        raise refuse(f"{me} is not the live Conductor {program}'s registry binds ("
                     + (f"its live row is {bound[0]}, -{int(bound[1]):03d}" if bound else "it has no live row") + ")")
    try:
        entry, call, background, before = call_proof(session, None, seat=oc_seat,
                                                     door=oc_seat.conductor_fork_door(returns, note))
        used, tokens, window = context_reading(session)
    except (OpenCodeError, OSError) as e:
        raise refuse(f"OpenCode could not be read for the call's proof or the context ({_first_line(e)})") from None
    oc_seat.check_fork_room(used, allow_high_context=allow_high_context, instead=oc_seat.CONDUCTOR_FORK_ROOM_INSTEAD,
                            who="Conductor")
    if used is None:
        print("⚠️ the Conductor's context reading is unknown (no measured model call); forking anyway", flush=True)
    model = dict(session.get("model") or {})
    if variant:
        model["variant"] = variant
    import gpt62_launch_guard
    try:
        gpt62_launch_guard.check_launch(model, agent=session.get("agent"), environ=env)
    except SystemExit as e:
        raise refuse(str(e.code).removeprefix("❌ ").rstrip(".")) from None
    from oc_common import context_profile, profile_target
    target = md.get("context_target")
    if not isinstance(target, (int, float)) or isinstance(target, bool):   # R6: the base's Conductor target
        target = profile_target(context_profile(model.get("id") or ""), window, role="conductor")
    metadata = {"kind": "fork", "fork_source": "conductor", "forked_from": me, "conductor_sid": me, "conductor_id": me,
                "conductor_n": n, "program": program, "program_core": core, "returns": " ".join(returns),
                "fork_point": "call", "fork_entry": entry, "fork_call": call,
                "fork_mode": "background" if background else "foreground", "variant": model.get("variant") or "",
                "model_ref": model_ref_str(model), "context_target": target, "fork_launch_pending": True,
                # The base's own Conductor keys, copied by the native fork, would mislead here: cleared explicitly.
                "launched_by": None, "quick_program": None, "manager_session": None}
    # Every launch-stamp key explicitly (fork_session merges the Conductor's copied metadata and its CONDUCTOR stamp).
    metadata = {**oc_seat.launch_stamp_for(launcher="oc_seat.fork_self_conductor", program=program,
                                           default="CONDUCTOR.fork"), **metadata}
    title = f"{program}-{n:03d} ▸ 🍴 Conductor fork · {', '.join(returns) if returns else 'note'}"
    adopted = oc_seat._manual_transfer(
        program, me, call=call,
        choice={"effort": model.get("variant") or None, "model_ref": model_ref_str(model)},
        n=n, input_id=lambda: _wake_input_id(me, entry))
    if adopted is not None:   # spec [ap:1AJIEE] §6.3: an adopted return's self-call feeds the engine's serial lane
        import conductor_fork_return
        waited = oc_seat._wait_manual_turn(adopted, call=call, background=background)
        if isinstance(waited, oc_seat.ConductorFork):
            return waited
        action_record = waited
        action = adopted["action"]
        import oc_kimi_seats
        allocated = None
        with start_lock(me) as (claims, save):
            try:
                try:
                    rows = oc_sessions()
                except (OpenCodeError, OSError) as e:
                    raise refuse(f"OpenCode's sessions could not be read ({_first_line(e)})") from None
                one_call(me, call, claims, rows)
                with oc_kimi_seats.launch_gate(model, agent=session.get("agent"), variant=model.get("variant")):
                    allocated = "starting"
                    sid = allocate(me, call, entry, title, metadata, before, claims, save)
                    allocated = sid
                    oc_seat._manual_fork_call("launched", action=action, attempt=1, native_id=sid, state="launching")
                    print(f"🍴 CONDUCTOR FORK {sid} · fork of {me} (Conductor -{n:03d} of {program}) · "
                          f"{model_ref_str(model)} · the engine's action {action}, attempt 1", flush=True)
                    if variant:
                        set_model(sid, model)
                    prompt = conductor_fork_return.conductor_fork_return_prompt(
                        sid=sid, base=me, n=n, program=program, record=action_record, runtime="opencode")
                    mid = send_first(sid, prompt, oc_seat.send_stamp_for("launch", leg=1))
                    settle_start(sid, call, mid, metadata, claims, save)
                    oc_seat._manual_fork_call("launched", action=action, attempt=1, native_id=sid, state="launched")
            except oc_kimi_seats.SeatLimit as e:
                oc_seat._manual_fork_call("launched", action=action, attempt=1, native_id="",
                                         state="refused", why=_first_line(e))
                raise refuse("the Kimi Code plan has no open seat for the fork (above)") from None
            except SystemExit as e:
                if allocated is None:
                    oc_seat._manual_fork_call("launched", action=action, attempt=1, native_id="",
                                             state="refused", why=_first_line(e))
                raise
        print(f"   first message {mid} · context {tokens:,}/{window:,} · boundary before {before}", flush=True)
        return oc_seat.EngineConductorFork(sid, call, background, action)
    try:
        quick = oc_seat.root_is_quick(program)
    except (Exception, SystemExit) as e:  # noqa: BLE001 — the variant is part of the contract: never guessed
        raise refuse(f"the root note of {program} could not be read for its policy.profile ({_first_line(e)})") from None
    import oc_kimi_seats
    with start_lock(me) as (claims, save):
        try:
            rows = oc_sessions()
        except (OpenCodeError, OSError) as e:
            raise refuse(f"OpenCode's sessions could not be read ({_first_line(e)})") from None
        one_call(me, call, claims, rows)        # no live-fork cap: one fork at a time is doctrine (§6, §14)
        try:
            beside = [as_row(s) for s in live_forks(me, rows)
                      if (s.get("metadata") or {}).get("fork_source") == "conductor"]
        except Exception as e:  # noqa: BLE001 — the beside lines only tell; the fork goes on
            beside = []
            print(f"⚠️  this Conductor's live forks could not be listed "
                  f"({_first_line(e).replace(' Nothing started.', '')}); forking anyway", flush=True)
        try:
            with oc_kimi_seats.launch_gate(model, agent=session.get("agent"), variant=model.get("variant")):
                sid = allocate(me, call, entry, title, metadata, before, claims, save)
                print(f"🍴 CONDUCTOR FORK {sid} · fork of {me} (Conductor -{n:03d} of {program}) · "
                      f"{model_ref_str(model)} · returns: {', '.join(returns) if returns else 'none'}"
                      + (" · note" if note else ""), flush=True)
                for r in beside:
                    print(f"⚠️ beside: {r['execution_id']} on {oc_seat._fork_returns(r)}, since "
                          f"{oc_seat._fork_since(r)}", flush=True)
                if variant:
                    set_model(sid, model)
                prompt = oc_seat.conductor_fork_prompt(
                    sid=sid, base=me, n=n, program=program, returns=list(returns), note=note, quick=quick,
                    beside=[f"{r['execution_id']} is handling {oc_seat._fork_returns(r)} since {oc_seat._fork_since(r)}"
                            for r in beside], runtime="opencode")
                mid = send_first(sid, prompt, oc_seat.send_stamp_for("launch", leg=1))   # §9.6 alone: no packet
                settle_start(sid, call, mid, metadata, claims, save)
        except oc_kimi_seats.SeatLimit:
            raise refuse("the Kimi Code plan has no open seat for the fork (above)") from None
    print(f"   first message {mid} · context {tokens:,}/{window:,} · boundary before {before}", flush=True)
    if not background:
        print("⚠️  this call runs in the foreground: its wait below is bounded by --max; run fork --self in the "
              "background (the `shell` tool's `background: true`) so that its end wakes you", flush=True)
    return oc_seat.ConductorFork(sid, call, background)


# ------------------------------------------------------------------------------------ the return door


# @beacon[
#   id=oc-manager-fork@start_conductor_return,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=An OpenCode Conductor's return-triggered fork (U3 P2, spec [ap:1AJIEE] §6.3-§6.4), reached through oc_seat.start_return_conductor_fork from the engine's armed action: admits only its program's live registry-bound Conductor with a completed turn and an unchanged boundary, then the Manager door's native transaction with the action key as the call (start lock, one action one fork with adoption on replay and an input conflict on a different candidate, allocate before the settled history, the boundary/metadata readback with the source-input race retained never replayed, --variant by set_model, first send of the stored packet through the common prompt, launch PATCH) with the return identity metadata (fork_point return, fork_action/fork_attempt/fork_creation_key/fork_return_ids; no fabricated fork_call or fork_entry). A base whose turn is open raises conductor_fork_return.Pending (the action stays pending, no attempt spent); a settled base whose history moved past the arm raises its BoundaryMoved, and the engine re-arms the same attempt on the current boundary (W10).,
# ]
def start_conductor_return(*, record, seat=None):
    """Fork an OpenCode Conductor at a worker's return, on the engine's proved return action (oc_seat fork
    --return-action; spec [ap:1AJIEE] §6.3). The base (`record["base"]["id"]`) must be a top-level OpenCode session
    labelled `kind: conductor`, not a fork, carrying the arm's program and conductor_n, and the live Conductor its
    program's registry binds; its turn must be completed (not busy, no pending inbox input) and its last message
    must still be the arm's completed-history boundary. The fork keeps its base's agent, model, level (the action's
    stored variant changes only the level), agent and location; its metadata is the return identity
    (fork_source conductor, fork_point return, fork_action/fork_attempt/fork_creation_key and the JSON-encoded
    fork_return_ids — no fabricated fork_call, the manual door's call identity) over the copied Conductor keys, with
    launched_by, quick_program and manager_session cleared. The first message is the action's stored packet through
    the common return prompt. The existing claims survive reply loss: a lost native fork reply keeps the action's
    claim starting and is never replayed, and a fork already carrying the action and attempt is adopted on replay
    (a different candidate is an input conflict). Returns the door's result dict. Raises SystemExit (Nothing
    started), or conductor_fork_return.Pending when the base's turn is open or the boundary moved: the action stays
    pending with the engine, no attempt spent."""
    import conductor_fork_return
    if seat is None:
        import oc_seat as seat
    oc_seat = seat  # CLI __main__ owns its module state; never import a second copy of it.
    from oc_pack import set_model
    refuse = lambda why: conductor_fork_return.refuse(why, record["action"])  # noqa: E731
    me = str(record["base"]["id"])
    boundary = record["base"].get("message")
    if not isinstance(boundary, str) or not boundary:
        raise refuse("the arm names no completed-history boundary for an OpenCode base")
    try:
        session = oc_get(f"/api/session/{me}", timeout=20)
    except (OpenCodeError, OSError) as e:
        raise refuse(f"the action's base {me} could not be read ({_first_line(e)})") from None
    if not isinstance(session, dict):
        raise refuse(f"the action's base {me} could not be read")
    md = session.get("metadata") if isinstance(session.get("metadata"), dict) else {}
    if md.get("kind") == "fork" or md.get("forked_from") or (session.get("fork") or {}).get("sessionID"):
        raise refuse(f"{me} is a fork, and a fork never forks")
    if not (md.get("kind") == "conductor" or (session.get("agent") == "conductor" and not md.get("kind"))):
        raise refuse(f"{me} is a {md.get('kind') or session.get('agent') or 'unlabelled'} session, not a Conductor")
    core, n = oc_seat.ap_core(str(md.get("program") or "")), md.get("conductor_n")
    if core != oc_seat.ap_core(record["program"]) or n != record["base"].get("number"):
        raise refuse(f"{me}'s metadata does not carry the arm's program and conductor_n")
    program = record["program"]
    try:
        bound = asyncio.run(oc_seat.current_conductor(program))
    except Exception as e:  # noqa: BLE001 — an unreadable registry proves nothing
        raise refuse(f"the registry of {program} could not be read ({_first_line(e)})") from None
    if not bound or bound[0] != me:
        raise refuse(f"{me} is not the live Conductor {program}'s registry binds ("
                     + (f"its live row is {bound[0]}, -{int(bound[1]):03d}" if bound else "it has no live row") + ")")
    try:
        used, tokens, window = context_reading(session)
    except (OpenCodeError, OSError) as e:
        raise refuse(f"the Conductor's context could not be read ({_first_line(e)})") from None
    oc_seat.check_fork_room(used, allow_high_context=bool(record.get("allow_high_context")),
                            instead=oc_seat.CONDUCTOR_FORK_ROOM_INSTEAD, who="Conductor")
    if not isinstance(used, (int, float)):
        print("⚠️  the Conductor's context reading is unknown (no measured model call); forking anyway", flush=True)
    try:
        ok, status = oc_status()
        busy = bool(ok and me in status)
        inbox = oc_inbox(me)
        newest = (oc_recent_messages(me, 1) or [{}])[0].get("id")
    except (OpenCodeError, OSError) as e:
        raise refuse(f"OpenCode could not be read for the base's boundary ({_first_line(e)})") from None
    if busy or inbox:
        raise conductor_fork_return.Pending(f"{me} is still working or holds a pending input; the base's turn must "
                                            "settle first")
    if newest != boundary:   # settled (not busy, no inbox) but moved on: the engine re-binds the same attempt (W10)
        raise conductor_fork_return.BoundaryMoved(
            f"{me}'s history moved past the armed boundary {boundary} (its newest message is {newest}); the arm "
            "re-binds to the current completed boundary", boundary=boundary, newest=newest)
    model = dict(session.get("model") or {})
    if record.get("variant"):
        model["variant"] = record["variant"]
    import gpt62_launch_guard
    try:
        gpt62_launch_guard.check_launch(model, agent=session.get("agent"))
    except SystemExit as e:
        raise refuse(str(e.code).removeprefix("❌ ").rstrip(".")) from None
    from oc_common import context_profile, profile_target
    target = md.get("context_target")
    if not isinstance(target, (int, float)) or isinstance(target, bool):   # R6: the base's Conductor target
        target = profile_target(context_profile(model.get("id") or ""),
                                 window if isinstance(window, int) and window > 0 else 1_000_000, role="conductor")
    metadata = {"kind": "fork", "fork_source": "conductor", "forked_from": me, "conductor_sid": me, "conductor_id": me,
                "conductor_n": n, "program": program, "program_core": core,
                "fork_point": "return", "fork_action": record["action"], "fork_attempt": record["attempt"],
                "fork_creation_key": record["candidate"], "fork_return_ids": json.dumps(record["returns"]),
                "fork_mode": "background", "variant": model.get("variant") or "",
                "model_ref": model_ref_str(model), "context_target": target, "fork_launch_pending": True,
                # The base's own Conductor keys, copied by the native fork, would mislead here: cleared explicitly.
                "launched_by": None, "quick_program": None, "manager_session": None}
    # Every launch-stamp key explicitly (fork_session merges the Conductor's copied metadata and its CONDUCTOR stamp).
    metadata = {**oc_seat.launch_stamp_for(launcher="oc_seat.fork_return_conductor", program=program,
                                           default="CONDUCTOR.fork"), **metadata}
    title = conductor_fork_return.fork_title(program=program, n=n, record=record)
    akey = f"return:{record['action']}:{record['attempt']}"
    import oc_kimi_seats
    with start_lock(me) as (claims, save):
        try:
            rows = oc_sessions()
        except (OpenCodeError, OSError) as e:
            raise refuse(f"OpenCode's sessions could not be read ({_first_line(e)})") from None
        adopted = _one_return_call(me, record, akey, claims, rows)
        if adopted:
            print(f"🍴 CONDUCTOR FORK {adopted} already carries return action {record['action']} "
                  f"(attempt {record['attempt']}); adopting it", flush=True)
            return {"execution_id": adopted, "adopted": True}
        try:
            with oc_kimi_seats.launch_gate(model, agent=session.get("agent"), variant=model.get("variant")):
                sid = allocate(me, akey, None, title, metadata, None, claims, save)
                print(f"🍴 CONDUCTOR FORK {sid} · fork of {me} (Conductor -{n:03d} of {program}) · "
                      f"{model_ref_str(model)} · return action {record['action']} (attempt {record['attempt']}, "
                      f"{len(record['returns'])} return(s))", flush=True)
                readback = oc_get(f"/api/session/{sid}", timeout=20)
                copied = (readback or {}).get("fork") or {}
                got_md = (readback or {}).get("metadata") if isinstance((readback or {}).get("metadata"), dict) else {}
                if copied.get("sessionID") != me or got_md.get("fork_action") != record["action"]:
                    print(f"⚠️ the fork {sid} exists but its readback does not carry this action's copy "
                          f"(fork {copied.get('sessionID')}); retained, never replayed: reconcile this action.",
                          flush=True)
                    raise conductor_fork_return.Pending(
                        f"the fork {sid} exists but its copied boundary/metadata did not read back as this action's; "
                        "the id is retained and never replayed")
                newest = (oc_recent_messages(me, 1) or [{}])[0].get("id")
                if newest != boundary:   # a source-input race won between the fork and the boundary witness
                    print(f"⚠️ the fork {sid} exists but {me}'s history moved past the armed boundary (a source-input "
                          f"race); retained, never replayed: reconcile this action.", flush=True)
                    raise conductor_fork_return.Pending(
                        f"a source input raced the fork {sid}; the id is retained and never replayed")
                if record.get("variant"):
                    set_model(sid, model)
                prompt = conductor_fork_return.conductor_fork_return_prompt(sid=sid, base=me, n=n, program=program,
                                                                            record=record, runtime="opencode")
                mid = send_first(sid, prompt, oc_seat.send_stamp_for("launch", leg=1))
                settle_start(sid, akey, mid, metadata, claims, save)
        except oc_kimi_seats.SeatLimit:
            raise refuse("the Kimi Code plan has no open seat for the fork (above)") from None
    print(f"   first message {mid} · boundary {boundary} · the engine's action {record['action']} is launched as "
          f"{sid}; the engine watches it", flush=True)
    return {"execution_id": sid}


def _one_return_call(base, record, akey, claims, rows):
    """One return action makes one fork: a fork on the server stamped with this action and attempt is the replay's
    adoption (the same candidate) or an input conflict (a different one), and the action's retained claim names the
    id to inspect, never a second launch. → the adopted fork's id, or None when this call may launch."""
    md_of = lambda s: s.get("metadata") if isinstance(s.get("metadata"), dict) else {}  # noqa: E731
    made = next((s for s in rows if md_of(s).get("forked_from") == base
                 and md_of(s).get("fork_action") == record["action"]
                 and md_of(s).get("fork_attempt") == record["attempt"]), None)
    if made is not None:
        if md_of(made).get("fork_creation_key") == record["candidate"]:
            return made["id"]
        raise SystemExit(f"❌ fork --return-action {record['action']}: a different candidate "
                         f"({md_of(made).get('fork_creation_key')}) already forked for attempt "
                         f"{record['attempt']}: an input conflict, never a second fork. Nothing started.")
    if akey in claims:
        known = claims[akey].get("id") or "outcome unknown (inspect this source/server)"
        raise SystemExit(f"❌ fork --return-action {record['action']}: this action already made a fork: {known}; "
                         "the claim is retained, never replayed. Nothing started.")
    return None
