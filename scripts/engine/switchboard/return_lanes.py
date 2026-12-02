"""U2's return lanes on the one Switchboard (contract [ap:YTGG90] §§5.1, 6.1–6.3, 6.10–6.11).

What a caller learns:

- ``ReturnLanes(switchboard)`` — the lanes on one board: ``event`` (one handling claim per established completion
  episode, then its own detached ``route_return`` child), ``fire_start`` (a U2 commitment's checks in the pass, then
  its start only by its own detached child — never ``_fire``'s synchronous start), ``start_outcome`` (U2's kind of the
  one settlement dispatcher: a completed start opens the next return watch and queues its factual line, never the
  default doorbell), ``step`` (the pass part) and ``clock`` (``return_clock``'s own timer case; no due item means no
  action child).
- The registered checks ``return_outcome_available``, ``return_rule_matches``, ``prepared_target_ready`` and
  ``return_clock_due`` — added to ``checks.CHECKS`` at import, before the rules file loads.
- The watch rows: rule ``return_route``, owner ``conductor:[ap:P]``, one per target; the armed requests, the episode
  claim and the processing cursor live in the row's body (``sb_watches.body``, §5.2). A U2 row never carries a
  ``landing``: its custody is its own body's episode, so the held-landing machinery never routes it through the bare
  resolver.

Lane 2's qualified delivery, the ``then`` grammar's arming, the lane-3 hook and the relay observations land with the
routing pieces; this module's settled surface is theirs to extend in place. No file outside ``engine/`` reaches the
store; outside scripts use ``oc.sh switchboard``.
"""
from __future__ import annotations

import re
import time

from ..store import Store
from . import actions, checks, commitments, digest, return_actions, watches

RETURN_WATCH_RULE = "return_route"        # an adopted return watch on one target (never the ordinary doorbell's)
RETURN_COMMITMENT_RULES = tuple(return_actions.RETURN_COMMITMENT_RULES)   # U2's armed-start rule(s)
RETURN_TIMER_RULES = ("return_clock",)    # U2's scheduled-clock timer rule(s)
EVENTS = ("seat.ended", "leg.changed", "conductor.seated", "action.done")   # the return_route rule's kinds (§6.11)

_CORE = re.compile(r"\[?ap:([A-Za-z0-9]+)\]?")


def _core(handle) -> str | None:
    m = _CORE.search(str(handle or ""))
    return m.group(1).upper() if m else None


def waits_on(w: dict, e: dict) -> bool:
    """Whether this event completes a U2 watch's target: its session, or (a socket or series row) the event's subject
    or series, by core."""
    target = w.get("target")
    if not target:
        return False
    if target == e.get("session"):
        return True
    core = _core(target)
    return bool(core and core in (str(e.get("subject") or "").upper(), str(e.get("series") or "").upper()))


# --------------------------------------------------------------------------- the registered checks

def _watch_of(ctx: checks.Ctx) -> dict | None:
    """The claimed return watch a routing check reads: the routing child passes it as the context's commitment."""
    return ctx.commitment if isinstance(ctx.commitment, dict) and ctx.commitment.get("rule") == RETURN_WATCH_RULE \
        else None


# @beacon[
#   id=engine-sb@return_outcome_available,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=U2's evidence check (contract YTGG90 §6.11): the claimed return's fixed-evidence snapshot is persisted on its watch row (the routing child gathered it in its own process first); an uncollected snapshot is pending I/O, never a failed match or an early acceptance.,
# ]
def return_outcome_available(ctx: checks.Ctx) -> checks.Check:
    """The claimed return's snapshot is present, with its exact source witnesses; absence is pending, never a match."""
    w = _watch_of(ctx)
    if w is None:
        return checks.Check(False, "no claimed return watch is on this context")
    snapshot = (w.get("episode") or {}).get("snapshot")
    if not snapshot:
        return checks.Check(False, "its evidence snapshot is not gathered yet (pending I/O, never a failed match)")
    return checks.Check(True, "its evidence snapshot is gathered")


# @beacon[
#   id=engine-sb@return_rule_matches,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=U2's ordered matching check (contract YTGG90 §6.11): the first authored lane-1 rule matched on the persisted snapshot, with the ledger of the other matching ids; no match or an unavailable source names lane 2 with its reason — never an invented outcome.,
# ]
def return_rule_matches(ctx: checks.Ctx) -> checks.Check:
    """The first authored match on the persisted snapshot, or the honest lane-2 reason."""
    w = _watch_of(ctx)
    if w is None:
        return checks.Check(False, "no claimed return watch is on this context")
    episode = w.get("episode") or {}
    snapshot, arms = episode.get("snapshot"), w.get("return_arms") or {}
    if not snapshot:
        return checks.Check(False, "its evidence snapshot is not gathered yet")
    from conductor_return_rules import ReturnRuleError, match_rule
    matched, unmatched = [], []
    for label, arm in sorted(arms.items()):
        if episode.get("claimed_by") not in (None, label):
            continue
        try:
            got = match_rule(arm.get("then", {}).get("rules") or [], snapshot.get("outcome") or {})
        except ReturnRuleError as error:
            unmatched.append(f"{label}: {error}")
            continue
        (matched if got else unmatched).append(f"{label}:{got['rule']['id']}" if got else f"{label}: no match")
    return checks.Check(bool(matched), "; ".join(matched or unmatched) or "no rule is armed on this watch")


# @beacon[
#   id=engine-sb@prepared_target_ready,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=U2's prepared-job check (contract YTGG90 §6.2): the named socket holds a real prompt for the compiled command, validated through the existing owners — never target_prompt_present's "unchanged since arming" test, which belongs to a prompt the author has not yet written; a fingerprint is evidence, never a freshness requirement.,
# ]
def prepared_target_ready(ctx: checks.Ctx) -> checks.Check:
    """The prepared job's socket holds its already-written prompt; changed since arming is not a failure."""
    c = ctx.commitment or {}
    socket = f"[ap:{c.get('socket')}]"
    note = checks._note(ctx, socket)
    from oc_seat import title_role
    role = title_role("", note)
    return checks.Check(bool(role), f"{socket} holds a {role} prompt" if role
                        else f"{socket} holds no prompt (no session_role: or dispatch: block)")


# @beacon[
#   id=engine-sb@return_clock_due,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=U2's scheduled-clock check (contract YTGG90 §6.8, §6.11): a stored instant that came due and is not yet fired, while the program's switch is on and no Manager's word has suspended it since arming — read only from the store's stored instant, claim and switch state; no due item means no action child.,
# ]
def return_clock_due(ctx: checks.Ctx) -> checks.Check:
    """A due, unfired, unsuspended scheduled item; the store is the only source."""
    items = due_items(ctx.store, ctx.program, ctx.now)
    return checks.Check(bool(items), "; ".join(f"{i.get('key')} due since {i.get('at')}" for i in items) or
                        "no scheduled item is due")


def due_items(store: Store, program: str | None, now: float) -> list[dict]:
    """The stored schedule's due items for one program (or every program when None): waiting, past its instant, its
    switch on, no suspending Manager's word since it was armed."""
    found = []
    for w in watches.live(store):
        if w.get("rule") != RETURN_WATCH_RULE:
            continue
        core = _core(w.get("program"))
        if program is not None and core != _core(program):
            continue
        rows = _switch(store)
        if rows.get(core or "", (0, 0))[0] or rows.get("*", (0, 0))[0]:
            continue
        for key, item in sorted((w.get("scheduled") or {}).items()):
            if item.get("state") != "waiting" or float(item.get("at") or 0) > now:
                continue
            since = float(item.get("armed_at") or 0)
            steers = [e for e in store.events(kinds=["steer.arrived"], program=w.get("program"), since=since)
                      if e.get("cause") in checks.SUSPENDING]
            if steers:
                continue
            found.append({**item, "key": key, "watch": w["id"], "program": w.get("program")})
    return found


def _switch(store: Store) -> dict:
    return {r["scope"]: (r["off"], r["opted_in"]) for r in store.read("SELECT * FROM sb_switch")}


checks.CHECKS.update({f.__name__: f for f in (
    return_outcome_available, return_rule_matches, prepared_target_ready, return_clock_due)})


# --------------------------------------------------------------------------- the lanes

# @beacon[
#   id=engine-sb@ReturnLanes,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=U2's return lanes on one board (contract YTGG90 §§5.1, 6.11): event() claims one completion episode per watch and hands it to its own detached route_return child; fire_start() runs a U2 commitment's checks in the pass and dispatches its start only to its own child (never _fire's synchronous start); start_outcome() is U2's kind of the one settlement dispatcher — a completed start opens the next return watch and queues its factual line, never the default doorbell; step() is the pass part (relay observations and held-delivery retry); clock() is return_clock's own timer case, no due item meaning no action child. The pass reads only the store and /proc; every fresh Workflowy read runs in a child.,
# ]
class ReturnLanes:
    """The return lanes on one board. ``world`` (tests) is the board's own."""

    def __init__(self, switchboard):
        self.sb = switchboard
        self.store: Store = switchboard.store
        self.meta = switchboard.meta

    # -- the event routing (the pass; store and /proc only)

    def event(self, w: dict, e: dict, now: float, world: dict) -> list[str]:
        """One U2 watch's completion event (contract §6.1): one handling claim per established episode, then its own
        detached routing child. A crash between the action's intent and the claim replays harmlessly: the claim and
        the once key keep it to one child."""
        episode = w.get("episode") or {}
        if episode.get("event") == e["id"]:
            return []
        rule_tag = f"watch:{w['id']}"
        row = actions.intend(self.store, "route_return", event=e["id"], rule=rule_tag, program=w.get("program"),
                             target=str(w.get("target")), now=now)
        if row is None:
            rows = self.store.read("SELECT * FROM sb_actions WHERE kind='route_return' AND event=? AND rule=?",
                                   (e["id"], rule_tag))
            row = return_actions._view(rows[0]) if rows else None
            if row is None:
                return []
        if (watches.update(self.store, w["id"], episode={"event": e["id"], "claimed_at": now,
                                                         "state": "routing"}) or {}).get("episode", {}).get("event") \
                != e["id"]:
            return []
        row = return_actions.annotate(self.store, row["id"], process={"intent": "spawn", "watch": w["id"]})
        if row is None:    # claimed or finished meanwhile: its child or the settler owns it
            return []
        return_actions.intend_once(self.store, row)   # the once key durable before the spawn (contract §6.11)
        fresh = return_actions.spawn(self.store, row, now=now)
        return [f"{w.get('program') or w.get('target')}: {w.get('target')} returned: its routing child took the "
                f"episode (pid {fresh.get('pid')})"]

    # -- the armed-start firing (the pass; the start itself runs in the child)

    def fire_start(self, c: dict, ended: dict, cause: dict, now: float, world: dict) -> list[str]:
        """A U2 commitment on its after-session's turn end (contract §6.11): its own checks, then its start dispatched
        to its detached ``run_return_start`` child — the pass never starts a seat."""
        rule = self.sb.rules.rules.get(c["rule"])
        failed, check = checks.run(rule.require, checks.Ctx(self.store, self.meta, now, ended, c, c["program"],
                                                            world))
        target = f"[ap:{c['socket']}]"
        if not self.sb.live(c["program"]):   # switched off: nothing started, nobody woken; told at its next message
            if failed is None:
                actions.would(self.store, "run_return_start", event=cause["id"], commitment=c["id"],
                              program=c["program"], target=target, why="switched off", now=now)
            why = f"the Switchboard was off when {c.get('after')} landed"
            return self._not_started(c, "suspended", why, self.sb.rules.text("suspended", commitment=c["label"],
                                                                             n=c["id"], why=why), cause, now)
        if failed is None:
            row = actions.intend(self.store, "run_return_start", event=cause["id"], commitment=c["id"],
                                 program=c["program"], target=target, now=now)
            if row is None:
                return []
            row = return_actions.annotate(self.store, row["id"],
                                          process={"intent": "spawn", "commitment": c["label"]})
            if row is None:
                return []
            return_actions.intend_once(self.store, row)   # the once key durable before the spawn (contract §6.11)
            fresh = return_actions.spawn(self.store, row, now=now)
            return [f"{c['label']}: its start dispatched to its own child (pid {fresh.get('pid')})"]
        if failed == "no_manager_steer_since":
            return self._not_started(c, "suspended", f"{failed}: {check.found}", self.sb.rules.text(
                "suspended", commitment=c["label"], n=c["id"], why=f"a Manager's word reached the program "
                                                                  f"({check.found})"), cause, now)
        return self._not_started(c, "held" if failed == "report_says_clear" else "failed", f"{failed}: {check.found}",
                                 self.sb.rules.text(rule.fail_text, author=c.get("author_socket") or c.get("after"),
                                                    target=target, check=failed, found=check.found), cause, now)

    # -- U2's kind of the one settlement dispatcher

    def start_outcome(self, c: dict, action: dict, event, now: float) -> list[str]:
        """The one settlement dispatcher's U2 kind (contract §6.11; engine ruling L035D4): a start whose outcome is
        known is finished here exactly once — done opens the next return watch on the worker's socket and queues its
        factual line, never the default doorbell; proved-not-happened fails the commitment and queues its line."""
        if action["state"] in ("intended", "would"):
            return [f"{c['label']}: its start's outcome is unknown; its child or the settler owns it"]
        if action["state"] == "done":
            return self._handoff_return(c, action, now)
        rule = self.sb.rules.rules.get(c["rule"])
        ev = action.get("evidence") or {}
        tail = " ".join(str(ev.get("output") or ev.get("why") or "").split())[-240:]
        return self._not_started(c, "failed", f"start {action['state']}", self.sb.rules.text(
            rule.fail_text, author=c.get("author_socket") or c.get("after"),
            target=f"[ap:{c['socket']}]", check="its start",
            found=f"exit {ev.get('exit', '?')}: {tail or 'no output'}"), {"id": event}, now)

    def _handoff_return(self, c: dict, action: dict, now: float) -> list[str]:
        """The arranged hand-off once its child's start happened, once, whole: the commitment fired (only from armed),
        its own watch released, the next return watch on the worker's socket, and the factual line in the digest."""
        rule = self.sb.rules.rules.get(c["rule"])
        target = f"[ap:{c['socket']}]"
        ev = action.get("evidence") or {}
        adopted = ev.get("adopted")
        how = "" if not adopted else (f" ({adopted} was already on its socket: adopted, never a second start)"
                                      if ev.get("why") else f" (its start's reply was lost; {adopted} on its socket "
                                                            "confirms the start)")
        with self.store.write("sb"):
            current = commitments.get(self.store, c["id"])
            if not current or current["state"] != "armed":
                return []
            commitments.change(self.store, c["id"], "fired", reason=f"adopted {adopted}" if adopted else "started",
                               now=now)
            self.sb._release(c, now)
            watches.open_row(self.store, target=target, program=c["program"], owner=f"conductor:{c['program']}",
                             mode="deliver", by=c["label"], rule=RETURN_WATCH_RULE, now=now)
            digest.add(self.store, c["program"], self.sb.rules.text(
                rule.text, time=time.strftime("%H:%M", time.gmtime(now)), author=c.get("author_socket")
                or c.get("after"), target=target, agent=c.get("agent"), commitment=c["label"]) + how, now=now)
        return [f"{c['label']}: started {target} on {c.get('agent')}; its return is watched by the return loop"]

    def _not_started(self, c: dict, state: str, reason: str, text: str, cause: dict, now: float) -> list[str]:
        """A U2 commitment that did not start: its new state and its line queued for its Conductor's next message.
        The qualified delivery (a wake at the send, resolved fresh in the child) lands with the routing piece; until
        then, and for a switched-off board, the line is queued — never a bare-resolve wake."""
        commitments.change(self.store, c["id"], state, reason=reason, now=now)
        if state in commitments.ENDED:
            self.sb._release(c, now)
        digest.add(self.store, c["program"], text, now=now)
        return [f"{c['label']}: {state} ({reason})"]

    # -- the pass part and the timer case

    def step(self, now: float, events: list[dict], world: dict | None = None) -> dict:
        """The pass's returns part (contract §6.11): relay targets read their SeriesStore in the timer pass; held
        lane-2 deliveries re-resolve. Both land with the routing pieces; with nothing armed this is honestly empty."""
        return {"did": [], "errors": []}

    def clock(self, rule, program: str, fired: int, now: float, world: dict) -> list[str]:
        """``return_clock``'s own timer case (contract §6.8): its due stored items. Scheduling arms with the
        return-arm piece; until then nothing is stored, so no due item and no action child."""
        return [f"{program}: scheduled item {item.get('key')} is due" for item in due_items(self.store, program, now)]


# --------------------------------------------------------------------------- the child's action bodies
# Each lands with its own piece (routing B/D, PAGE D, COMMITMENT C); until then an intended row settles closed-
# unresolved — registered but unreachable in production, never a stand-in effect.

def route_action(store, row, act, *, now=None, settle: bool = False) -> str:
    from . import return_actions
    return return_actions.unbuilt("route_return")(store, row, act, now=now, settle=settle)


def page_action(store, row, act, *, now=None, settle: bool = False) -> str:
    from . import return_actions
    return return_actions.unbuilt("run_page")(store, row, act, now=now, settle=settle)


def start_action(store, row, act, *, now=None, settle: bool = False) -> str:
    from . import return_actions
    return return_actions.unbuilt("run_return_start")(store, row, act, now=now, settle=settle)
