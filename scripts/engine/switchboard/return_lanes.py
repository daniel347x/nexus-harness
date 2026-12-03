"""U2's return lanes on the one Switchboard (contract [ap:YTGG90] §§5.1, 6.1–6.3, 6.7, 6.10–6.11).

What a caller learns:

- ``ReturnLanes(switchboard)`` — the lanes on one board: ``arm`` (one U1 operation's custody: one return watch per
  target, one commitment per `then` start, keyed by ``(program, operation, label)``, a repeat of the identical request
  adopting and any change under the same identity an input conflict), ``event`` (one handling claim per established
  completion episode, then its own detached ``route_return`` child), ``fire_start`` (a U2 commitment's checks in the
  pass, its start only by its own detached child — never ``_fire``'s synchronous start), ``start_outcome`` (U2's kind
  of the one settlement dispatcher: a completed start opens the next return watch and queues its factual line, never
  the default doorbell), ``status`` (return-status's read-only projection), ``step`` (the pass part) and ``clock``
  (``return_clock``'s own timer case; no due item means no action child).
- The registered checks ``return_outcome_available``, ``return_rule_matches``, ``prepared_target_ready`` and
  ``return_clock_due`` — added to ``checks.CHECKS`` at import, before the rules file loads.
- The watch rows: rule ``return_route``, owner ``conductor:[ap:P]``, one per target; the armed requests, the episode
  claim, its snapshot and the processing cursor live in the row's body (``sb_watches.body``, §5.2). A U2 row never
  carries a ``landing``: its custody is its own body's episode, so the held-landing machinery never routes it through
  the bare resolver.
- ``deliver`` — lane 2's delivery (§6.7): the current Conductor resolved by the engine's qualified answer
  (``meta.rules.acting_conductor`` on a fresh Meta view, in the caller's own process — never the bare ``.conductor``
  field and never ``_resolve``), then the existing wake action, digest attachment and Door. UNKNOWN is held pending on
  the row — never a failed wake and never a death; a Conductor proven not live (or a sealed program) holds its notice
  as a held digest line for the successor, the Manager alert remaining ``conductor_gone``'s own route.
- ``lane3_off`` — the complete off path (§6.10): exactly ``{"route": "conductor", "reason": "The fork lane is off."}``,
  no side effects, before any provider is resolved or imported. ``LANE3_PROVIDER`` — the one code-owned slot, ``None``
  until U3 installs its fork lane in its own reviewed commit; ``lane3_provider`` — its resolver, run only in the
  action child, only at the no-rule boundary, only after explicit off is ruled out.

The pass reads only the store and /proc; every fresh Workflowy read, native turn-end read and policy read runs in a
child. No file outside ``engine/`` reaches the store; outside scripts use ``oc.sh switchboard``.
"""
from __future__ import annotations

import re
import time

from ..meta.rules import acting_conductor, conductor_now
from ..seats.clock import RETRY_AFTER   # a held UNKNOWN delivery is tried again after this, as a held landing's is
from ..store import Store
from . import actions, checks, commitments, digest, return_actions, watches
from conductor_return_rules import ReturnRuleError, extract_outcome, match_rule, parse_then, compile_then_start

import json

RETURN_WATCH_RULE = "return_route"        # an adopted return watch on one target (never the ordinary doorbell's)
RETURN_COMMITMENT_RULES = tuple(return_actions.RETURN_COMMITMENT_RULES)   # U2's armed-start rule(s)
RETURN_TIMER_RULES = ("return_clock",)    # U2's scheduled-clock timer rule(s)
EVENTS = ("seat.ended", "leg.changed", "conductor.seated", "action.done")   # the return_route rule's kinds (§6.11)

LANE3_PROVIDER: str | None = None   # U3's slot (contract §6.10; U3 lock 1AJIEE §5.1): a "module:Class" path, None
                                    # until U3 P3 installs its fork lane in its own reviewed commit. No config file,
                                    # table, registry, daemon or adoption record of its own.

# Test seams (production leaves every one None): the child builds its own board and readers; a test monkeypatches the
# module attribute, never an environment variable or a production switch.
BOARD = None            # store → the child's Switchboard (defaults: the live Seats and Meta on that store)
TURN_END = None         # session → a ``seat_turn.TurnEnd`` (defaults: ``seat_turn.turn_end``)
NOTE_READER = None      # handle → the note text (defaults: the checks' reader)
POLICY_READER = None    # program → the policy mapping (defaults: U1's own lookup, conductor_bookkeeping._context)
PROVIDER_LOADER = None  # switchboard → the lane-3 provider or None (defaults: ``lane3_provider``)

_CORE = re.compile(r"\[?ap:([A-Za-z0-9]+)?]")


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


def _child_board(store: Store):
    """The action child's own board (its Meta, its Seats, its Door): ``BOARD`` (tests) replaces it. ``Switchboard``
    is imported here: the package's own module is still loading when this module is imported."""
    if BOARD is not None:
        return BOARD(store)
    from ..meta import Meta
    from ..seats import Seats
    seats = Seats(store)
    from . import Switchboard
    return Switchboard(store, seats, Meta(store, seats))


def _turn_end(session: str):
    if TURN_END is not None:
        return TURN_END(session)
    import seat_turn
    return seat_turn.turn_end(session)


def _note(sb, handle: str) -> str:
    if NOTE_READER is not None:
        return NOTE_READER(handle)
    return checks._note(checks.Ctx(sb.store, sb.meta, 0, world=sb.world), handle)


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
    snapshot = episode.get("snapshot") or {}
    if not snapshot:
        return checks.Check(False, "its evidence snapshot is not gathered yet")
    matched, unmatched = [], []
    for label, arm in sorted((w.get("return_arms") or {}).items()):
        for rule in arm.get("then", {}).get("rules") or []:
            try:
                outcome = extract_outcome(snapshot, rule["when"])
                got = match_rule([rule], outcome) if outcome.get("available") else None
            except ReturnRuleError as error:
                got, outcome = None, None
            if got:
                matched.append(f"{label}:{got['rule']['id']}")
            elif outcome is not None:
                unmatched.append(f"{label}: {outcome.get('reason')}")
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


# --------------------------------------------------------------------------- the lane-3 hook

# @beacon[
#   id=engine-sb@lane3_off,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=U2's complete off path (contract YTGG90 §6.10): exactly {route: conductor, reason: "The fork lane is off."} — no provider resolved or imported, no act chunk read, no fork, claim or account, and no side effect; an on_return hint cannot override it. Called at the no-rule boundary before the slot's resolver runs.,
# ]
def lane3_off(context: dict) -> dict:
    """The fork lane is off: the established return goes to the current Conductor with its queue."""
    return {"route": "conductor", "reason": "The fork lane is off."}


# @beacon[
#   id=engine-sb@lane3_provider,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=The one code-owned slot's resolver (contract YTGG90 §6.10; U3 lock 1AJIEE §5.1): None while LANE3_PROVIDER is None — no provider installed, every such return to lane 2; otherwise one construction of the named "module:Class" path with the board. Runs only in the action child, only at the no-rule boundary, only after explicit off is ruled out; an import or construction failure routes to lane 2 with its reason (the boundary catches it).,
# ]
def lane3_provider(switchboard):
    """The lane-3 provider, or None: the slot's ``module:Class``, constructed with the board."""
    if not LANE3_PROVIDER:
        return None
    import importlib
    module_name, _, class_name = LANE3_PROVIDER.rpartition(":")
    module = importlib.import_module(module_name)
    return getattr(module, class_name)(switchboard)


def _series_state(series: str) -> dict:
    """The relay series' own state (the child and pass read it through the one store owner)."""
    from oc_relay import SeriesStore
    return SeriesStore(series).read()


def _series_owner_alive(state) -> bool:
    from oc_relay import owner_alive
    return bool(owner_alive(state))


def _policy_map(program: str):
    """The program's policy mapping, read fresh here in the action child through U1's own lookup
    (``conductor_bookkeeping._context``: the quick policy, else the root note's ``policy:``, else the page
    ConductorState's ``stage_configuration`` names) — never the root note alone, never a copy stored at arming.
    → (policy or None, why)."""
    if POLICY_READER is not None:
        try:
            return POLICY_READER(program), ""
        except Exception as error:  # noqa: BLE001 — an unreadable policy routes to lane 2 with that reason
            return None, f"{type(error).__name__}: {error}"
    import asyncio

    def read():
        from conductor_bookkeeping import BookkeepingRuntime, _context
        from oc_seal import SealClient as Workflowy

        async def go():
            async with Workflowy() as wf:
                return (await _context(program, BookkeepingRuntime(wf))).get("policy")
        return asyncio.run(go())
    try:
        return read(), ""
    except Exception as error:  # noqa: BLE001 — the boundary routes the reason, never a guessed policy
        return None, f"{type(error).__name__}: {' '.join(str(error).split())[:160]}"


def _is_off(dial) -> bool:
    """``off`` is the string or YAML's false (an unquoted ``conductor_fork: off`` parses to False); scoped or unknown
    forms go to an installed provider as data (contract §6.10, U2-F6)."""
    return dial is False or (isinstance(dial, str) and dial.strip().lower() == "off")


# --------------------------------------------------------------------------- the lanes

# @beacon[
#   id=engine-sb@ReturnLanes,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=U2's return lanes on one board (contract YTGG90 §§5.1, 6.11): arm() retains each authored input and one watch per target; event() retains the original episode and send identity on duplicate observations and dispatches a later arm's candidate without replacing its prior owner. The child compares native witnesses before promoting that candidate. fire_start() dispatches only its own child; start_outcome() completes the one owner's hand-off; step() handles relay observations and retained notices; clock() dispatches due stored actions. The pass reads only the store and /proc; fresh Workflowy and native reads run in a child.,
# ]
class ReturnLanes:
    """The return lanes on one board. ``world`` (tests) is the board's own: ``alive`` replaces a claimant-liveness
    read, ``spawn_action`` the child spawn."""

    def __init__(self, switchboard):
        self.sb = switchboard
        self.store: Store = switchboard.store
        self.meta = switchboard.meta

    # -- arming (the U1 adapter's boundary; called from oc.sh switchboard return-arm)

    def arm(self, request: dict, *, by: str, now: float | None = None) -> dict:
        """Arm one U1 operation's return custody (contract §§5.2, 6.2–6.3): the exact stored targets, the validated
        ``then`` grammar, one ``return_start`` commitment per authored start (an identical existing arrangement
        joined, a conflicting one refused), the schedule's instants stored. → {operation, watches, commitments,
        receipts}; raises ReturnRuleError (input_conflict) for a change under the same identity."""
        now = time.time() if now is None else now
        if not isinstance(request, dict) or request.get("schema_version") != 1:
            raise ReturnRuleError("The arming request needs schema_version 1.", code="malformed_rule",
                                  field="schema_version")
        program, page = request.get("program"), request.get("page")
        operation, input_sha = request.get("operation"), request.get("input_sha256")
        for name, value in (("program", program), ("page", page), ("operation", operation),
                            ("input_sha256", input_sha)):
            if not isinstance(value, str) or not value.strip():
                raise ReturnRuleError(f"The arming request needs its {name}.", code="malformed_rule", field=name)
        targets = request.get("targets")
        if not isinstance(targets, list) or not targets:
            raise ReturnRuleError("The arming request names no target.", code="malformed_rule", field="targets")
        jobs = [{"key": t.get("job")} for t in targets if isinstance(t, dict)]
        then = parse_then(request.get("then"), jobs=jobs)          # the grammar refused before any effect
        on_return = request.get("on_return")
        if on_return is not None and not isinstance(on_return, dict):
            raise ReturnRuleError("on_return is opaque JSON-compatible data, not prose.", code="malformed_rule",
                                  field="on_return")
        watches_made, commitments_made, receipts = [], [], []
        opened = []
        for target in targets:
            label = str((target or {}).get("label") or f"job:{(target or {}).get('job')}")
            key = f"{operation}:{label}"
            existing = self._arm_record(program, target, key)
            record = {"schema_version": 1, "operation": operation, "page": page, "input_sha256": input_sha,
                      "label": label, "target": target, "then": then, "on_return": on_return,
                      "max_s": (target or {}).get("max_s"), "armed_at": now, "armed_by": by}
            if existing is not None:
                same = all(existing.get(field) == record.get(field)
                           for field in ("operation", "input_sha256", "max_s"))
                same = same and existing.get("target") == record["target"] \
                    and existing.get("then") == record["then"] and existing.get("on_return") == record["on_return"]
                if not same:
                    raise ReturnRuleError(
                        f"{program} already arms {label} of {operation} with a different request; arming the same "
                        "identity again adopts only an identical request.", code="input_conflict",
                        field=f"return_arm.{key}")
                receipts.append({"adopted": key, "watch": (existing.get("watch_ids") or [None])[0],
                                 "commitments": existing.get("commitments") or {}})
                watches_made += list(existing.get("watch_ids") or [])
                commitments_made += list((existing.get("commitments") or {}).values())
                continue
            made = self._open_target(program, target, label, key, record, by=by, now=now)
            opened.append(made)
            watches_made += made["watches"]
            receipts.append({"armed": key, "watch": made["watch"]})
        for made in opened:                                   # commitments after every record is written, so a
            made_now = self._commit_then(made, by=by, now=now)  # rule:ID or job:KEY after resolves its own target
            commitments_made += made_now["commitments"]
            made["commitment_map"] = made_now["commitment_map"]
            receipts[-len(opened) + opened.index(made)]["commitments"] = made_now["commitment_map"]
        return {"operation": operation, "watches": watches_made, "commitments": commitments_made,
                "receipts": receipts}

    def _arm_record(self, program: str, target: dict, key: str) -> dict | None:
        for w in watches.live(self.store):
            if w.get("rule") != RETURN_WATCH_RULE or _core(w.get("program")) != _core(program):
                continue
            record = (w.get("return_arms") or {}).get(key)
            if record is not None:
                return {**record, "watch_ids": [w["id"]]}
        return None

    def _open_target(self, program: str, target: dict, label: str, key: str, record: dict, *, by: str,
                     now: float) -> dict:
        """Retain each arm's authored input on its existing watch, without replacing an owned episode's target."""
        t = target or {}
        kind = t.get("kind", "seat")
        session, series, socket = t.get("session"), t.get("series"), t.get("socket")
        target_name = series or session or socket or f"job:{t.get('job')}"
        owner = f"conductor:{program}"
        w = watches.open_row(self.store, target=str(target_name), program=program, owner=owner,
                             mode="deliver" if self.sb.opted_in(program) else "mirror", by=by,
                             rule=RETURN_WATCH_RULE, now=now)
        arms = dict(w.get("return_arms") or {})
        arms[key] = record
        watches.update(self.store, w["id"], return_arms=arms,
                       return_target=(w.get("return_target") if w.get("episode") else None) or {
                           "kind": kind, "session": session, "series": series, "socket": socket,
                           "job": t.get("job"), "input_id": t.get("input_id")})
        return {"watch": w["id"], "watches": [w["id"]], "record": record, "program": program}

    def _commit_then(self, made: dict, *, by: str, now: float) -> dict:
        """One target's authored starts as commitments, after every arm record of the request is written: a
        ``job:KEY`` or ``wait:KEY`` after resolves its own watch; a ``rule:ID`` after waits for its producing start
        (its commitment when that start is established, never before its id exists)."""
        record, program = made["record"], made["program"]
        commitment_map, pending = {}, {}
        for rule in record["then"].get("rules") or []:
            if rule["action"]["kind"] != "start":
                continue
            after = rule["after"]
            after_session = None
            if after["kind"] == "job":
                row, other = self._record_of_label(program, record["operation"], after.get("key"))
                if other is not None:
                    after_session = (other.get("target") or {}).get("session")
            elif after["kind"] == "wait":
                other = next((w for w in record["then"].get("waits") or [] if w.get("key") == after.get("key")),
                             None)
                if other is not None:
                    after_session = (other.get("target") or {}).get("session")
            elif after["kind"] == "rule":
                pending[rule["id"]] = rule
                continue
            else:                                         # a clock rule's schedule is stored, not a commitment
                continue
            cid = self._commit_start(program, rule, after=after_session, by=by, now=now)
            commitment_map[rule["id"]] = cid
        if commitment_map or pending:
            self._merge_arm(record, commitments=commitment_map, pending=pending)
        return {"commitments": list(commitment_map.values()), "commitment_map": commitment_map}

    def _record_of_label(self, program: str, operation: str, key):
        """The armed record of one label of this operation (a ``job:KEY`` after), with its watch row."""
        for w in watches.live(self.store):
            if w.get("rule") != RETURN_WATCH_RULE or _core(w.get("program")) != _core(program):
                continue
            for arm_key, rec in (w.get("return_arms") or {}).items():
                if rec.get("operation") != operation:
                    continue
                if rec.get("label") in (key, f"job:{key}") or (rec.get("target") or {}).get("job") == key:
                    return w, rec
        return None, None

    def _merge_arm(self, record: dict, **fields) -> None:
        key = f"{record['operation']}:{record['label']}"
        for w in watches.live(self.store):
            arms = w.get("return_arms") or {}
            if key in arms:
                arms[key] = {**arms[key], **fields}
                pending = {**(w.get("pending_starts") or {}), **fields.get("pending", {})}
                watches.update(self.store, w["id"], return_arms=arms, pending_starts=pending)
                return

    def _commit_start(self, program: str, rule: dict, *, after, by: str, now: float) -> int:
        """One authored start as a Switchboard commitment (contract §6.2): compiled through U1's real owner, one live
        commitment per socket; an identical existing arrangement is joined, a conflicting one refused. The commitment
        keeps no watch of its own: it fires from its ``after`` session's turn end, and the return watch on that
        target outlives it — a failed start must never close the return watch."""
        action = rule["action"]
        compiled = compile_then_start(rule, refs={"socket": action["socket"], "program": program,
                                                  "page": None})          # $page is not a start token of U1's list
        agent = (compiled.get("parsed") or {}).get("agent")
        command = [compiled["verb"], *compiled.get("argv")]   # the commitment's command is the whole launcher line
        held = commitments.armed_on(self.store, action["socket"])
        if held is not None:
            if held.get("rule") in tuple(RETURN_COMMITMENT_RULES) + ("author_to_worker",) and \
                    held.get("program") == program and held.get("command") == command and \
                    (held.get("after") or None) == (after or None):
                return held["id"]                     # the same arrangement: joined, never a second owner
            raise ReturnRuleError(
                f"[ap:{held.get('socket')}] is already armed by {held['label']} ({held['state']}) with a different "
                "arrangement; a conflicting hand-off cannot run and is refused, never a second owner.",
                code="input_conflict", field=f"then.rules[{rule['id']}].action.socket")
        c = commitments.make(self.store, program=program, socket=action["socket"], watch=None, agent=agent,
                             command=command, made_by=by, rule="return_start", now=now,
                             body={"after": after, "author_socket": None, "rule_id": rule["id"]})
        return c["id"]

    def schedule(self, program: str, key: str, item: dict, *, now: float | None = None) -> dict:
        """One scheduled clock start, stored on the program's return watch (contract §6.8): the instant, its claim
        state and its action. A past instant is due on the next pass; restarting fires the same key once."""
        w = next((w for w in watches.live(self.store) if w.get("rule") == RETURN_WATCH_RULE
                  and _core(w.get("program")) == _core(program)), None)
        if w is None:
            raise ReturnRuleError(f"{program} holds no return watch to schedule on; arm its targets first.",
                                  code="missing_reference", field="after.at")
        scheduled = dict(w.get("scheduled") or {})
        scheduled[key] = {**item, "state": "waiting", "armed_at": time.time() if now is None else now}
        return watches.update(self.store, w["id"], scheduled=scheduled)

    # -- the event routing (the pass; store and /proc only)

    def event(self, w: dict, e: dict, now: float, world: dict) -> list[str]:
        """Claim the first completion, or retain a newly armed candidate beside the old episode.

        Meta carries no input generation. Only the child may compare native witnesses; the pass never replaces
        an owned or pending notice merely because Meta supplied another event id. An unarmed turn claims nothing.
        """
        episode = w.get("episode") or {}
        arm_keys = list(w.get("return_arms") or {})
        candidate = bool(episode.get("state") in ("owned", "waking"))
        if episode.get("event") == e["id"] or episode.get("state") in ("routing", "claimed") \
                or w.get("pending_episode") \
                or (e.get("kind") == "action.done" and episode.get("state") in ("owned", "waking")):
            return []
        if candidate:
            consumed = {key for old in [episode, *(w.get("return_episodes") or {}).values()]
                        for key in old.get("arm_keys", [])}
            arm_keys = [key for key in arm_keys if key not in consumed]
            if not arm_keys:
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
        claimed = {"event": e["id"], "claimed_at": now, "state": "claimed", "route_action": row["id"],
                   "arm_keys": arm_keys}
        if candidate:
            watches.update(self.store, w["id"], pending_episode=claimed)
        else:
            _save_episode(self.store, w["id"], claimed)
        row = return_actions.annotate(self.store, row["id"], process={"intent": "spawn", "watch": w["id"]})
        if row is None:    # claimed or finished meanwhile: its child or the settler owns it
            return []
        return_actions.intend_once(self.store, row)   # the once key durable before the spawn (contract §6.11)
        self._spawn(row, now=now)
        return [f"{w.get('program') or w.get('target')}: {w.get('target')} returned: its routing child took the "
                f"episode"]

    def _spawn(self, row: dict, *, now: float | None = None) -> dict:
        spawner = self.sb.world.get("spawn_action")
        return (spawner or return_actions.spawn)(self.store, row, now=now)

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
            # One dispatch per commitment: the action key is the commitment's, so a later turn end of the same
            # after-session cannot re-fire it while its start is still in flight (the settlement dispatcher fires it).
            row = actions.intend(self.store, "run_return_start", event=None, commitment=c["id"],
                                 program=c["program"], target=target, now=now)
            if row is None:
                return []
            row = return_actions.annotate(self.store, row["id"],
                                          process={"intent": "spawn", "commitment": c["label"],
                                                   "cause": cause.get("id")})
            if row is None:
                return []
            return_actions.intend_once(self.store, row)
            self._spawn(row, now=now)
            return [f"{c['label']}: its start dispatched to its own child"]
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
        its own watch released, the next return watch on the worker's socket, the factual line in the digest, and any
        ``rule:ID``-chained arrangement of the arm completed onto that watch."""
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
            w = watches.open_row(self.store, target=target, program=c["program"], owner=f"conductor:{c['program']}",
                                 mode="deliver" if self.sb.opted_in(c["program"]) else "mirror", by=c["label"],
                                 rule=RETURN_WATCH_RULE, now=now)
            digest.add(self.store, c["program"], self.sb.rules.text(
                rule.text, time=time.strftime("%H:%M", time.gmtime(now)), author=c.get("author_socket")
                or c.get("after"), target=target, agent=c.get("agent"), commitment=c["label"]) + how, now=now)
        return [f"{c['label']}: started {target} on {c.get('agent')}; its return is watched by the return loop"]

    def _not_started(self, c: dict, state: str, reason: str, text: str, cause: dict, now: float) -> list[str]:
        """A U2 commitment that did not start: its new state and its line. A definite failure tells its Conductor
        once, through the qualified delivery (the engine's current address, resolved at the send — never a bare
        _resolve wake); held and suspended stay live, their line queued for the Conductor's next message."""
        commitments.change(self.store, c["id"], state, reason=reason, now=now)
        if state in commitments.ENDED:
            self.sb._release(c, now)
        if state == "failed":
            got = deliver(self.sb, c["program"], text, event=(cause or {}).get("id"),
                          rule=f"return:{c['label']}", now=now, fresh=False)   # the pass's own notice: the indexed
                                                                                 # view, never a fresh read in it
            if "delivered" in got:
                return [f"{c['label']}: {state} ({reason}); its Conductor {got.get('delivered')} told"]
            digest.add(self.store, c["program"], text, held=True, now=now)   # never a lost notice: the successor's
            return [f"{c['label']}: {state} ({reason}); its notice held ({got.get('held')})"]   # first message
        digest.add(self.store, c["program"], text, now=now)
        return [f"{c['label']}: {state} ({reason})"]

    # -- return-status's projection (read only)

    def status(self, program: str | None = None) -> dict:
        """``return-status`` (contract §5.3): the return watches with their arms, episodes and schedule, U2's actions,
        the pending once keys and the program's queued lines."""
        core = _core(program)
        rows = [w for w in watches.live(self.store)
                if w.get("rule") == RETURN_WATCH_RULE and (not core or _core(w.get("program")) == core)]
        acts = [{k: r[k] for k in ("id", "kind", "event", "commitment", "rule", "program", "target", "key", "state",
                                   "would", "intended_at", "done_at")}
                for r in self.store.read("SELECT * FROM sb_actions WHERE kind IN "
                                         "('route_return','run_page','run_return_start','prepare_message') "
                                         "ORDER BY id DESC LIMIT 50")]
        pending = [dict(r) for r in self.store.read("SELECT key, intent_at FROM engine_once WHERE outcome IS NULL "
                                                    "AND key LIKE 'sb:%' ORDER BY intent_at LIMIT 50")]
        return {"watches": rows, "actions": acts, "pending": pending, "digest": digest.queued(self.store, program),
                "due": due_items(self.store, program, time.time())}

    # -- the pass part and the timer case

    def step(self, now: float, events: list[dict], world: dict | None = None) -> dict:
        """The pass's returns part (contract §6.11): a lane-2 delivery held on UNKNOWN is re-routed after
        ``RETRY_AFTER`` through its own child — UNKNOWN is never a death and never a bare-resolve wake; a relay
        target's SeriesStore is read here (never ``relay wait`` in the keeper): an active check or repair is running
        work, not a return; only its exposed stop or finished series is the external return; a dead owner's recovery
        routes to its Conductor, never ``relay start`` again."""
        said = []
        for w in watches.live(self.store):
            if w.get("rule") != RETURN_WATCH_RULE or watches.on_duty(w) or w.get("mode") != "deliver":
                continue
            hold = (w.get("episode") or {}).get("hold") or {}
            if hold.get("kind") == "unknown" and now - float(hold.get("at") or 0) >= RETRY_AFTER:
                said += self._reroute_hold(w, now)
            target = w.get("return_target") or {}
            if target.get("kind") == "relay" and target.get("series"):
                said += self._relay(w, target["series"], now, world or self.sb.world)
        return {"did": said, "errors": []}

    def _reroute_hold(self, w: dict, now: float) -> list[str]:
        row = actions.intend(self.store, "route_return", event=None, rule=f"watch:{w['id']}",
                             program=w.get("program"), target=str(w.get("target")), now=now)
        if row is None:
            return []                                   # its child or the settler owns the key already
        watches.update(self.store, w["id"], episode={**(w.get("episode") or {}), "hold": None, "state": "claimed"})
        row = return_actions.annotate(self.store, row["id"], process={"intent": "spawn", "watch": w["id"]})
        if row is None:
            return []
        return_actions.intend_once(self.store, row)
        self._spawn(row, now=now)
        return [f"{w.get('program')}: {w.get('target')}'s held delivery re-routes (UNKNOWN is not death)"]

    def _relay(self, w: dict, series: str, now: float, world: dict) -> list[str]:
        """One relay target's observation (contract §6.11): the series' own state decides — an exposed stop or a
        finished series is the external return, once; running work (a check or a repair among them) is not a return;
        a dead owner routes its existing recovery to the Conductor, once per stop generation, never a second start."""
        program = w.get("program")
        episode = w.get("episode") or {}
        if episode.get("state") in ("claimed", "routing", "owned", "handled", "fired", "rearmed", "waking"):
            return []
        try:
            state = (world.get("series_state") or _series_state)(series)
            alive = (world.get("series_owner_alive") or _series_owner_alive)(state)
        except Exception as error:  # noqa: BLE001 — an unreadable state decides nothing
            return [f"{program}: {series}'s state could not be read ({type(error).__name__}: "
                    f"{' '.join(str(error).split())[:120]}); nothing decided"]
        if not state:
            return []
        if state.get("outcome") and state.get("ended"):
            row = actions.intend(self.store, "route_return", event=None, rule=f"watch:{w['id']}",
                                 program=program, target=str(w.get("target")), now=now)
            if row is None:
                return []
            watches.update(self.store, w["id"], episode={"event": None, "claimed_at": now, "state": "claimed",
                                                         "series": series, "outcome": state.get("outcome"),
                                                         "ended": state.get("ended")})
            row = return_actions.annotate(self.store, row["id"], process={"intent": "spawn", "watch": w["id"],
                                                                          "series": series})
            if row is None:
                return []
            return_actions.intend_once(self.store, row)
            self._spawn(row, now=now)
            return [f"{program}: {series} stopped ({state.get('outcome')}): its routing child took the episode"]
        if not state.get("outcome") and alive is False:
            mark = w.get("mark") or {}
            generation = str(state.get("ended") or state.get("stop_generation") or "unknown")
            if mark.get("relay_recovery") == generation:
                return []                               # told once per stop generation
            watches.update(self.store, w["id"], mark={**mark, "relay_recovery": generation})
            digest.add(self.store, program, f"{series}'s owner is gone with no outcome; its recovery is with its "
                                            f"Conductor (the relay is not started again).", now=now)
            return [f"{program}: {series}: its dead owner's recovery routed to its Conductor"]
        return []                                       # running work, a check or a repair among them: not a return

    def clock(self, rule, program: str, fired: int, now: float, world: dict) -> list[str]:
        """``return_clock``'s own timer case (contract §6.8): each due stored item fires once through its own child,
        keyed by the scheduled key — a restart, missed passes, off/on and a Manager's suspension preserve one
        scheduled key. A start item fires through its armed commitment's own checks (an admission, cap or P9 failure
        reaches lane 2 with the failed check and receipt); no due item means no action child."""
        said = []
        for item in due_items(self.store, program, now):
            action = item.get("action") or {}
            if action.get("kind") == "start":
                c = commitments.armed_on(self.store, action.get("socket") or item.get("target"))
                if c is None or c.get("rule") not in RETURN_COMMITMENT_RULES:
                    digest.add(self.store, program, f"{program}'s scheduled start {item['key']} has no armed "
                                                    f"commitment on its socket; nothing was started.", now=now)
                    continue
                said += self.fire_start(c, {"id": fired, "kind": "timer.fired"}, {"id": fired}, now, world)
                continue
            kind = "run_page" if action.get("kind") == "page" else "route_return"
            row = actions.intend(self.store, "run_page" if kind == "run_page" else "route_return", event=None,
                                 rule=f"clock:{item['key']}", program=program,
                                 target=str(item.get("target") or ""), now=now)
            if row is None:
                continue                                   # its child or the settler owns the key already
            watches.update(self.store, item["watch"],
                           scheduled={**(self._scheduled(item["watch"]) or {}), **{item["key"]:
                                           {**item, "state": "fired", "fired_at": now}}})
            row = return_actions.annotate(self.store, row["id"], process={"intent": "spawn", "scheduled": item["key"]})
            if row is not None:
                return_actions.intend_once(self.store, row)
                self._spawn(row, now=now)
                said.append(f"{program}: scheduled item {item['key']} is due: its child took it")
        return said

    def _scheduled(self, watch_id: int) -> dict | None:
        rows = self.store.read("SELECT body FROM sb_watches WHERE id=?", (watch_id,))
        return (json.loads(rows[0]["body"]) if rows and rows[0]["body"] else {}).get("scheduled")


# --------------------------------------------------------------------------- lane 2's delivery

# @beacon[
#   id=engine-sb@return_deliver,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=Lane 2's delivery (contract YTGG90 §6.7; the adjudicator's note 0GBBAR §6): the current Conductor resolved by the engine's qualified answer — acting_conductor on a FRESH Meta view, in the caller's own process, never the bare .conductor field and never _resolve — then the existing wake action, digest attachment and Door (_wake's pre-resolved session). UNKNOWN holds pending on the row: never a failed wake, never a death, never an older row, never a started successor. A Conductor proven not live, or a sealed program, holds its notice as a held digest line for the successor (While nobody was here:), the Manager alert remaining conductor_gone's own route.,
# ]
def deliver(sb, program: str, text: str, *, watch_id: int | None = None, event=None, rule=None, now=None,
            again: bool = False, fresh: bool = True) -> dict:
    """One lane-2 notice to the program's current Conductor, resolved here by the qualified rule. ``fresh`` (the
    route child's send) re-reads Meta now; the pass's own notices resolve on the engine's latest indexed view — the
    same qualified rule, never a Workflowy read inside the pass. → ``delivered`` with the wake's receipt,
    ``held-unknown`` or ``held-nobody`` with its reason."""
    try:
        view = sb.meta.program(program, fresh=fresh)
    except Exception as error:  # noqa: BLE001 — the registry itself unread: UNKNOWN, never a death
        return _hold(sb, watch_id, "unknown", f"its registry could not be read ({type(error).__name__})", now=now)
    current, why = acting_conductor(view)
    if current:
        got = sb._wake(f"conductor:{program}", text, event=event, rule=rule, program=program, now=now,
                       session=current["session"], again=again)
        if got is not None:
            state = (got.get("receipt") or {}).get("state")
            if state in ("delivered", "pending"):
                return {"delivered": current["session"], "wake": got, "number": current.get("number")}
            if state in ("refused", "uncertain", "failed"):
                # nothing delivered: refused sent nothing (the key is free, ``again`` may retry it), an uncertain
                # or failed wake is never replayed — the digest stays queued and the return stays pending
                return {"refused": current["session"], "wake": got, "why": f"its wake is {state}"}
        rows = sb.store.read("SELECT * FROM sb_actions WHERE kind='wake' AND event IS ? AND rule=?",
                             (event, rule))
        state = rows[0]["state"] if rows else None
        if state == "refused":
            return {"refused": current["session"], "why": "its wake was refused before; nothing was sent yet"}
        if state == "intended":
            # another child is mid-send under the same key: hold on UNKNOWN — the retry re-resolves, never a
            # second message (the once key carries the send)
            return _hold(sb, watch_id, "unknown", "its wake is already in flight under its own key", now=now)
        return {"delivered": current["session"], "wake": got, "number": current.get("number")}
    if why.startswith("UNKNOWN"):
        return _hold(sb, watch_id, "unknown", why, now=now)
    digest.add(sb.store, program, text, held=True, now=now)   # nobody home or sealed: the successor's first message
    return {"held": "nobody", "why": why}


def _hold(sb, watch_id: int | None, kind: str, why: str, *, now=None) -> dict:
    if watch_id is not None:
        episode = watches.live(sb.store)
        row = next((w for w in episode if w["id"] == watch_id), None)
        if row is not None:
            watches.update(sb.store, watch_id,
                           episode={**(row.get("episode") or {}), "hold": {"kind": kind, "why": why, "at": now}})
    return {"held": kind, "why": why}


# --------------------------------------------------------------------------- the routing child

def _snapshot(sb, w: dict, *, now: float) -> dict:
    """The awaited episode's fixed evidence, gathered here in the child (contract §6.11): the native turn end of the
    exact awaited input, the current output note, and its gate records — absence stays unavailable, never an empty
    success. The claim's own completion witness rides in ``identity`` (the stable return id is read from U1's
    existing owners against it, never re-derived): Claude's ``record.last_input_uuid`` and ``result.cursor``, an
    OpenCode closing idle marker's id with the newest user message before it. The P2 extraction snapshot's shape
    (``conductor_return_rules``)."""
    session = ((w.get("return_target") or {}).get("session")) or w.get("target")
    turn = _turn_end(str(session)) if session and not str(session).startswith("[ap:") else None
    native = {"phase": "unobserved", "messages": [], "input_id": None}
    identity = None
    if turn is not None:
        ended = {"done": "ended", "attention": "ended", "failed": "ended"}.get(turn.phase, turn.phase or "unknown")
        evidence = getattr(turn, "evidence", None) or {}
        native = {"phase": ended, "raw_phase": turn.phase, "error": turn.error, "reasons": list(turn.reasons),
                  "messages": _final_messages(turn), "input_id": _input_id(turn)}
        if str(session).startswith("cc-"):
            record = evidence.get("record") or {}
            identity = {"kind": "seat", "backend": "claude", "input": record.get("last_input_uuid"),
                        "cursor": (evidence.get("result") or {}).get("cursor")}
        else:
            idle = evidence.get("idle") or {}
            messages = evidence.get("messages") or []
            marker = next((i for i, m in enumerate(messages) if isinstance(m, dict) and m.get("id") == idle.get("id")),
                          len(messages))
            users = [m.get("id") for m in messages[:marker] if isinstance(m, dict) and m.get("type") == "user"]
            identity = {"kind": "seat", "backend": "opencode", "idle": idle.get("id"),
                        "last_user": users[-1] if users else None}
    handle = (w.get("return_target") or {}).get("socket") or w.get("target")
    note = _note(sb, str(handle)) if handle else ""
    return {"native": native, "note": note, "note_prompt": None, "identity": identity,
            "gate_records": _gate_records(note), "episode": {"ended": now}}


def _final_messages(turn) -> list[str]:
    """The awaited episode's own final messages as text (both backends), oldest first."""
    evidence = getattr(turn, "evidence", None) or {}
    out = []
    for message in evidence.get("messages") or []:
        if isinstance(message, str):
            out.append(message)
        elif isinstance(message, dict):
            text = message.get("text") or message.get("content") or ""
            out.append(text if isinstance(text, str) else "")
    record = evidence.get("record") or {}
    result = evidence.get("result") or {}
    text = result.get("text") or record.get("last_message") or ""
    if text:
        out.append(text if isinstance(text, str) else "")
    return [m for m in out if isinstance(m, str) and m.strip()]


def _input_id(turn) -> str | None:
    evidence = getattr(turn, "evidence", None) or {}
    record = evidence.get("record") or {}
    return record.get("last_input_uuid") or evidence.get("input_id")


def _save_episode(store: Store, watch_id: int, episode: dict, *, promote: bool = False) -> dict:
    """Keep each route's evidence on its watch; a later arm cannot erase an earlier owner's receipt."""
    w = watches.view(store.read("SELECT * FROM sb_watches WHERE id=?", (watch_id,))[0])
    pending = w.get("pending_episode") or {}
    route_id = episode.get("route_action")
    if not promote and route_id and pending.get("route_action") == route_id:
        return watches.update(store, watch_id, pending_episode={**pending, **episode})
    episodes = dict(w.get("return_episodes") or {})
    previous = w.get("episode") or {}
    existing = episodes.get(str(route_id)) or (previous if previous.get("route_action") == route_id else {})
    episode = {**existing, **episode}
    if previous.get("route_action"):
        episodes[str(previous["route_action"])] = previous
    if route_id:
        episodes[str(route_id)] = episode
    current = promote or not previous.get("route_action") or previous.get("route_action") == route_id
    return watches.update(store, watch_id, return_episodes=episodes,
                          **({"episode": episode} if current else {}),
                          **({"pending_episode": None} if promote else {}))


def _route_watch(store: Store, w: dict, row: dict) -> dict:
    """Read the episode and authored targets belonging to this route, not a later arm's newest target."""
    pending = w.get("pending_episode") or {}
    episode = ((w.get("return_episodes") or {}).get(str(row["id"]))
               or (pending if pending.get("route_action") == row["id"] else None) or w.get("episode") or {})
    arms = w.get("return_arms") or {}
    if "arm_keys" in episode:
        arms = {key: arms[key] for key in episode["arm_keys"] if key in arms}
    target = (next(iter(arms.values()), {}).get("target") or w.get("return_target") or {})
    return {**w, "episode": episode, "return_arms": arms, "return_target": target}


def _awaited_input(w: dict, snapshot: dict) -> bool:
    """A supplied input is the authored witness, never replaced by two agreeing latest-turn reads."""
    expected = (w.get("return_target") or {}).get("input_id")
    witness = snapshot.get("identity") or {}
    observed = witness.get("input") if witness.get("backend") == "claude" else witness.get("last_user")
    return not expected or expected == observed


# @beacon[
#   id=engine-sb@return_identity,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=The completion episode's stable return id (contract YTGG90 §6.10): consume U1's unchanged id against the already durable native witness and authored input; relay evidence uses its terminal basis and U1's normalized ended clock. Replay keeps the original witness and id; newest-turn mismatches remain qualified and cannot support owned.,
# ]
def _establish_return_id(sb, w: dict, episode: dict, snapshot: dict, *, now=None) -> dict:
    """The completion episode's stable return id (contract §6.10; U1 identity rule GPD1Z1 §6.12), read in the child
    from U1's existing owners — ``seat_return_evidence`` / ``relay_return_evidence`` — and persisted once on the
    claimed episode. The claim's own witness (``_snapshot``'s ``identity``, or a relay claim's series, outcome and
    ended clock) must name this exact completion or input generation: U1 reads the seat's *newest* turn, so a newer
    turn is another episode, and its id is never used. → the episode fields to persist: ``return_id`` (U1's own
    value, unchanged), or ``return_id_why`` — a qualified absence that can never support ``owned``."""
    if (episode or {}).get("return_id"):
        return {}                                    # a re-route or duplicate keeps the id it already carries
    program = w.get("program")
    target = w.get("return_target") or {}
    try:
        import conductor_bookkeeping as bookkeeping
        if target.get("kind") == "relay":
            series = target.get("series") or (episode or {}).get("series")
            claimed = bookkeeping.relay_return_evidence(str(series), program=program,
                                                        observed_at=(episode or {}).get("claimed_at") or now)
            if claimed and str(claimed.get("series") or "") == str(series or "") \
                    and claimed.get("completion_basis") == "The relay owner's terminal outcome and ended clock" \
                    and claimed.get("returned_at") == bookkeeping._utc((episode or {}).get("ended")):
                return {"return_id": claimed["return_id"]}
            return {"return_id_why": "the relay owner's stop identity is another episode or unreadable"}
        session = target.get("session") or w.get("target")
        if not session or str(session).startswith("[ap:"):
            return {"return_id_why": "its target names no native session"}
        claimed = bookkeeping.seat_return_evidence(str(session), program=program)
        witness = (snapshot or {}).get("identity") or {}
        armed_input = target.get("input_id")
        if claimed is None:
            return {"return_id_why": "U1's newest turn is another completion, or this one cannot be read"}
        if witness.get("backend") == "claude":
            same = claimed.get("completion_input_id") is not None \
                and claimed.get("completion_input_id") == witness.get("input") \
                and claimed.get("completion_cursor") == witness.get("cursor")
            if same and armed_input and claimed.get("completion_input_id") != armed_input:
                same = False                         # the arm named this exact awaited input
        else:
            same = claimed.get("completion_id") is not None and claimed.get("completion_id") == witness.get("idle")
            if same and armed_input and witness.get("last_user") != armed_input:
                same = False                         # the awaited input is not the newest user message before the marker
        if same:
            return {"return_id": claimed["return_id"]}
        return {"return_id_why": "U1's identity names another completion than the claimed witness"}
    except Exception as error:  # noqa: BLE001 — a failed or raising read is a qualified absence, never lane 2's stop
        return {"return_id_why": f"the return identity could not be read ({type(error).__name__})"}


_GATE = re.compile(r"```yaml\s*\n(gate_record:[\s\S]*?)```", re.I)


def _gate_records(note: str) -> list[dict]:
    """The gate records parsed from the current output note, in note order (P2's current-record selection reads
    them); an unparsed block stays visible as unparsed."""
    from oc_common import extract_yaml_block
    records = []
    for match in _GATE.finditer(note or ""):
        block = extract_yaml_block(match.group(0), "gate_record") or {}
        parsed = block.get("gate_record") if isinstance(block, dict) else None
        if isinstance(parsed, dict):
            records.append({"target": parsed.get("target"), "target_version": parsed.get("target_version"),
                            "fields": {k: v for k, v in parsed.items() if k not in ("target", "target_version")},
                            "continuation": bool(parsed.get("continuation"))})
        else:
            records.append({"unparsed": True})
    return records


def route_action(store: Store, row: dict, act, *, now=None, settle: bool = False) -> str:
    """Persist the claimed witness and original clock before U1's identity lookup, then match or route.

    A later arm's candidate is compared here without destroying the earlier episode. A replay reads that same
    persisted snapshot and id; a durable provider owner precedes policy selection and suppresses a second wake.
    """
    watches.ensure(store)                         # a child may arrive before any pass created the tables
    sb = _child_board(store)
    watch_id = int(str(row.get("rule") or "watch:0").split(":")[-1])
    rows = store.read("SELECT * FROM sb_watches WHERE id=?", (watch_id,))
    if not rows:
        return _close(store, row, act, "failed", {"why": f"its watch {watch_id} is gone"}, now=now)
    w = watches.view(rows[0])
    w = _route_watch(store, w, row)
    if settle:
        return _settle_route(sb, store, row, act, w, now=now)
    program = w.get("program")
    now_now = time.time() if now is None else now
    episode = w.get("episode") or {}
    snapshot = episode.get("snapshot") or _snapshot(sb, w, now=now_now)
    episode = {**episode, "snapshot": snapshot, "returned_at": episode.get("returned_at", now_now)}
    _save_episode(store, w["id"], episode)             # durable before the owner's later native read
    raw = watches.view(store.read("SELECT * FROM sb_watches WHERE id=?", (w["id"],))[0])
    if (raw.get("pending_episode") or {}).get("route_action") == row["id"]:
        prior = (raw.get("episode") or {}).get("snapshot") or {}
        same = snapshot.get("identity") is not None and snapshot.get("identity") == prior.get("identity")
        if same or not _awaited_input(w, snapshot):
            watches.update(store, w["id"], pending_episode=None)
            return _close(store, row, act, "done",
                          {"duplicate": same, "why": "the candidate is not a newly awaited completion"}, now=now)
        _save_episode(store, w["id"], episode, promote=True)
        watches.update(store, w["id"], return_target=w.get("return_target") or {})
    identity = _establish_return_id(sb, w, episode, snapshot, now=now_now)
    episode = {**episode, **identity}
    _save_episode(store, w["id"], episode)
    w = _route_watch(store, watches.view(store.read("SELECT * FROM sb_watches WHERE id=?", (w["id"],))[0]), row)
    ctx = checks.Ctx(store, sb.meta, now or time.time(), {"id": row.get("event"), "kind": "route_return"}, w,
                     program, sb.world)
    failed, check = checks.run(["return_outcome_available"], ctx)
    if failed is not None:
        return _close(store, row, act, "failed", {"why": f"return_outcome_available: {check.found}"}, now=now)
    arms = w.get("return_arms") or {}
    matched, ledger, first_outcome = None, [], None
    for label in sorted(arms):
        arm = arms[label]
        for rule in arm.get("then", {}).get("rules") or []:
            if not _awaited_input(w, snapshot):
                continue
            try:
                outcome = extract_outcome(snapshot, rule["when"])
            except ReturnRuleError as error:
                outcome = {"available": False, "source": (rule.get("when") or {}).get("source"),
                           "reason": str(error)}
            if outcome.get("available"):
                got = match_rule([rule], outcome)
                if got:
                    ledger.append(got["rule"]["id"])
                    if matched is None:
                        matched = (label, arm, got)
                        first_outcome = outcome
                elif first_outcome is None:
                    first_outcome = outcome
    snapshot["outcome"] = first_outcome or {
        "available": False, "source": "native_last_line",
        "reason": "no armed source could be read for this episode; the boundary names it"}
    _save_episode(store, w["id"], {**episode, "snapshot": snapshot})
    w = _route_watch(store, watches.view(store.read("SELECT * FROM sb_watches WHERE id=?", (w["id"],))[0]), row)
    if matched is None:
        return _boundary(sb, store, row, act, w, episode, snapshot, now=now)
    label, arm, got = matched
    got = {**got, "matched_ids": ledger}
    return _matched(sb, store, row, act, w, episode, label, arm, got, now=now)


def _matched(sb, store: Store, row: dict, act, w: dict, episode: dict, label: str, arm: dict, got: dict,
             *, now=None) -> str:
    """The matched rule's exact action (contract §6.2): none records and queues; rearm retains the open row; wake is
    lane 2; page and start fire their own child under the armed identity."""
    now = time.time() if now is None else now
    rule_id = got["rule"]["id"]
    action = got["rule"]["action"]
    kind = action["kind"]
    value = ((episode.get("snapshot") or {}).get("outcome") or {}).get("value")
    line = (f"{w.get('target')} returned: rule {rule_id} matched ({got['source']} = {value!r}); "
            f"{len(got.get('matched_ids') or [])} rule(s) matched, first chosen")
    if kind == "rearm":
        _save_episode(store, w["id"], {**episode, "state": "rearmed", "handled_at": now})
        _close(store, row, act, "done", {"rule": rule_id, "action": kind}, now=now)
        return f"{label}:{rule_id}: still running; its watch is retained, no paid re-arm"
    if kind == "none":
        _save_episode(store, w["id"], {**episode, "state": "handled", "handled_at": now})
        digest.add(store, w.get("program"), line, now=now)
        watches.close_row(store, w["id"], now=now)
        _close(store, row, act, "done", {"rule": rule_id, "action": kind}, now=now)
        return f"{label}:{rule_id}: recorded and queued, no gate and no new decision"
    if kind == "wake":
        _save_episode(store, w["id"], {**episode, "state": "waking", "handled_at": now})
        got_delivery = deliver(sb, w.get("program"), line, watch_id=w["id"], event=row.get("event"),
                               rule=f"return:{rule_id}", now=now)
        if "delivered" not in got_delivery:
            _close(store, row, act, "done", {"rule": rule_id, "action": kind, **got_delivery}, now=now)
            why = got_delivery.get("held") or got_delivery.get("refused") or "unknown"
            return f"{label}:{rule_id}: lane 2 held ({why}: {' '.join(str(got_delivery.get('why') or '').split())[:120]})"
        watches.close_row(store, w["id"], now=now)
        _close(store, row, act, "done", {"rule": rule_id, "action": kind, **got_delivery}, now=now)
        return f"{label}:{rule_id}: lane 2 to {got_delivery.get('delivered')} with its queue"
    if kind == "page":
        return _fire_action(sb, store, row, act, w, episode, "run_page", f"page:{arm.get('operation')}",
                            {"page": action.get("page"), "operation": arm.get("operation"), "rule": rule_id},
                            line, now=now)
    if kind == "start":
        cid = ((arm.get("commitments") or {}).get(rule_id))
        c = commitments.get(store, cid) if cid else None
        if c is None or c.get("state") != "armed":
            return _boundary(sb, store, row, act, w, episode, (episode.get("snapshot") or {}), now=now,
                             why=f"its start's commitment is not armed ({cid})")
        sb_returns = sb.returns if getattr(sb, "returns", None) is not None else ReturnLanes(sb)
        said = sb_returns.fire_start(c, {"id": row.get("event"), "kind": "route_return", "session": None},
                                     {"id": row.get("event")}, now, sb.world)
        _save_episode(store, w["id"], {**episode, "state": "fired", "handled_at": now, "rule": rule_id})
        _close(store, row, act, "done", {"rule": rule_id, "action": kind}, now=now)
        return f"{label}:{rule_id}: its armed start dispatched ({'; '.join(said)})"
    return _boundary(sb, store, row, act, w, episode, (episode.get("snapshot") or {}), now=now,
                     why=f"the matched action kind {kind!r} has no dispatch")


def _fire_action(sb, store: Store, row: dict, act, w: dict, episode: dict, kind: str, rule_tag: str,
                 process: dict, line: str, *, now=None) -> str:
    """One matched PAGE (or start) action: its child's intent under its own key, the spawn, the episode marked."""
    now = time.time() if now is None else now
    fresh = actions.intend(store, kind, event=row.get("event"), rule=rule_tag, program=w.get("program"),
                           target=str(row.get("target")), now=now)
    if fresh is None:
        rows = store.read("SELECT * FROM sb_actions WHERE kind=? AND rule=?", (kind, rule_tag))
        fresh = return_actions._view(rows[0]) if rows else None
        if fresh is None:
            return _close(store, row, act, "failed", {"why": f"its {kind} intent could not be recorded"}, now=now)
    fresh = return_actions.annotate(store, fresh["id"], process={"intent": "spawn", **process})
    if fresh is not None:
        return_actions.intend_once(store, fresh)
        spawner = sb.world.get("spawn_action")
        (spawner or return_actions.spawn)(store, fresh, now=now)
    _save_episode(store, w["id"], {**episode, "state": "fired", "handled_at": now})
    digest.add(store, w.get("program"), line, now=now)
    watches.close_row(store, w["id"], now=now)
    _close(store, row, act, "done", {"fired": kind, "action_row": fresh["id"] if fresh else None}, now=now)
    return f"{kind} dispatched under {rule_tag} (action {fresh['id'] if fresh else '?'})"


# @beacon[
#   id=engine-sb@owned_return,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=The ownership predicate U3 P3 consumes (contract YTGG90 §6.10): a scalar action id, would=0, this program, intended-or-done, and evidence.returns naming this exact watch and stable return id. Malformed ids and unproved ownership visibly fall back to lane 2. A durable matching owner remains discoverable after interruption before the watch's owned write.,
# ]
def owned_return(store: Store, action_id, program: str, watch_id: int, return_id: str | None) -> tuple[bool, str]:
    """The ownership predicate of the no-rule boundary (contract §6.10; DECISION XFNOKE item 2) — **the seam U3 P3
    consumes**: an ``owned`` answer is honoured only when the named action durably owns THIS exact return episode.
    All four must hold, read from the store here in the route child: the id names an ``sb_actions`` row with
    ``would = 0``; its ``program`` is this watch's program (the same ``[ap:CORE]``); its state is ``intended`` or
    ``done`` (a failed or refused action owns nothing); and its own row durably names this exact return — its
    ``evidence.returns`` is a list containing ``{"watch": ‹this watch id›, "return_id": ‹this episode's stable
    return id›}`` exactly as the ReturnContext gave them, written by its owner before it answered. Anything else is
    lane 2 with the failed condition: no such row, another program's action, an action naming another return or
    watch, a failed one, or an episode with no established return id."""
    if not isinstance(action_id, (int, str)) or isinstance(action_id, bool):
        return False, "the owned action identity is malformed; it names no existing action"
    rows = store.read("SELECT * FROM sb_actions WHERE id=?", (action_id,))
    if not rows:
        return False, "the owned action does not exist in the store"
    row = return_actions._view(rows[0])
    if row.get("would"):
        return False, "the owned action is a would-have record, not a claim"
    if _core(row.get("program")) != _core(program):
        return False, "the owned action belongs to another program"
    if row.get("state") not in ("intended", "done"):
        return False, f"the owned action's state is {row.get('state')}: a failed or refused action owns nothing"
    if not return_id:
        return False, "this episode has no established return id"
    returns = (row.get("evidence") or {}).get("returns")
    named = isinstance(returns, list) and any(
        isinstance(entry, dict) and entry.get("watch") == watch_id and entry.get("return_id") == return_id
        for entry in returns)
    if not named:
        return False, "the owned action names another return or watch"
    return True, ""


def _durable_owner(store: Store, w: dict, episode: dict):
    """Rediscover the already durable provider claim after an interrupted ownership acknowledgement."""
    if not episode.get("return_id"):
        return None
    for row in store.read("SELECT id FROM sb_actions WHERE would=0 AND state IN ('intended','done')"):
        holds, _ = owned_return(store, row["id"], w.get("program"), w["id"], episode["return_id"])
        if holds:
            return {"route": "owned", "action": row["id"]}
    return None


def _boundary(sb, store: Store, row: dict, act, w: dict, episode: dict, snapshot: dict, *, now=None,
              why: str | None = None) -> str:
    """The no-rule boundary (contract §§6.1, 6.10): the program's policy read fresh here through U1's own lookup;
    ``off`` answered by ``lane3_off``; an installed provider routed with the §6.10 context — ``owned`` honoured only
    through ``owned_return``, the durable-ownership predicate, and then **no delivery at all**: the episode claim
    records ``state: owned`` with ``owner: {action: ID}`` and the route closes done, its owner settling the return.
    Duplicate observations do not replace that claim; only a later authored arm can propose a new episode.
    Everything else — no provider, a
    failure, an unowned or unrelated action, an episode with no established return id, an unreadable policy — lane 2
    with its reason."""
    now = time.time() if now is None else now
    program = w.get("program")
    route = None
    policy, policy_why = _policy_map(program)
    if policy is None:
        context = _context_map(sb, w, episode, snapshot, policy=None)
        route = {"route": "conductor", "reason": f"the policy could not be read ({policy_why})"}
    else:
        dial = policy.get("conductor_fork") if isinstance(policy, dict) else None
        context = _context_map(sb, w, episode, snapshot, policy=policy)
        if _is_off(dial):
            route = lane3_off(context)               # before any provider is resolved or imported (§6.10)
        else:
            try:
                provider = (PROVIDER_LOADER or lane3_provider)(sb)
            except Exception as error:  # noqa: BLE001 — an import or construction failure routes to lane 2
                provider, route = None, {"route": "conductor", "reason": f"the fork provider could not be resolved "
                                                                         f"({type(error).__name__}: {' '.join(str(error).split())[:120]})"}
            if provider is None and route is None:
                route = {"route": "conductor", "reason": "no fork provider is installed"}
            if provider is not None:
                try:
                    got = provider.route(context)
                except Exception as error:  # noqa: BLE001 — a provider failure is lane 2, visibly
                    got = {"route": "conductor", "reason": f"the fork provider failed ({type(error).__name__}: "
                                                           f"{' '.join(str(error).split())[:120]})"}
                if not isinstance(got, dict) or got.get("route") not in ("conductor", "owned"):
                    got = {"route": "conductor", "reason": f"the fork provider returned an unowned result "
                                                           f"({got!r})"[:240]}
                if got.get("route") == "owned":
                    holds, owned_why = owned_return(store, got.get("action"), program, w["id"],
                                                    context.get("return_id"))
                    if not holds:
                        identity_why = (episode or {}).get("return_id_why")
                        got = {"route": "conductor",
                               "reason": owned_why + (f" ({identity_why})" if "return id" in owned_why
                                                      and identity_why else "")}
                route = got
    if why:
        route = {**route, "reason": f"{route.get('reason')}: {why}"}
    if route.get("route") == "owned":
        _save_episode(store, w["id"], {**episode, "state": "owned", "owner": {"action": route["action"]},
                                       "boundary": route, "hold": None})
        _close(store, row, act, "done", {"boundary": route}, now=now)
        return f"owned by action {route['action']}: nothing delivered; its owner settles this return"
    text = f"{w.get('target')} returned: {route.get('reason')}."
    _save_episode(store, w["id"], {**episode, "state": "routing", "boundary": route})
    got_delivery = deliver(sb, program, text, watch_id=w["id"], event=row.get("event"),
                           rule=f"return:{row.get('rule')}", now=now)
    if "delivered" in got_delivery:
        watches.close_row(store, w["id"], now=now)
        said = f"lane 2 to {got_delivery.get('delivered')} ({route.get('reason')})"
    elif "refused" in got_delivery:
        _save_episode(store, w["id"], {**episode, "state": "waking", "boundary": route,
                                       "delivery": got_delivery})   # pending: nothing sent; again= may retry
        said = f"lane 2 held ({got_delivery.get('refused')}: {' '.join(str(got_delivery.get('why') or '').split())[:120]})"
    else:
        said = f"lane 2 held ({got_delivery.get('held')}: {' '.join(str(got_delivery.get('why') or '').split())[:120]})"
    _close(store, row, act, "done", {"boundary": route, **got_delivery}, now=now)
    return said


def _context_map(sb, w: dict, episode: dict, snapshot: dict, *, policy) -> dict:
    """The §6.10 ReturnContext, one mapping, ``schema_version: 1`` — its keys are the contract's list: schema
    version, canonical program, owner address and current tenure/session with coverage; stable return id, native
    completion/input generation and returned-at provenance; target and output with the exact fixed fields already
    read; the source U1 operation/page/input digest and its start receipts; the exact stored ``then`` and opaque
    ``on_return``; live-row and previous-job references; a reference to the same engine digest, not a copy; available
    output-size/context observations, each with its basis or unavailable reason; and the program's policy mapping as
    data. The policy is read at the boundary, never stored."""
    program = w.get("program")
    tenure, coverage = None, {}
    try:
        view = sb.meta.program(program, fresh=True)
        tenure, coverage = view.conductor, dict(getattr(view, "coverage", None) or {})
    except Exception:  # noqa: BLE001 — the context names the gap; the delivery re-resolves anyway
        coverage = {"why": "its view could not be read"}
    arms = w.get("return_arms") or {}
    arm = next(iter(arms.values()), {}) if arms else {}
    return {
        "schema_version": 1,
        "program": program,
        "owner": f"conductor:{program}",
        "tenure": tenure,
        "coverage": coverage,
        "return_id": (episode or {}).get("return_id"),
        "episode": {"event": (episode or {}).get("event"), "generation": snapshot.get("identity"),
                    "returned_at": (episode or {}).get("returned_at")},
        "target": w.get("return_target") or {},
        "fields": {"outcome": (snapshot.get("outcome") or {}) if isinstance(snapshot, dict) else {},
                   "native_phase": (snapshot.get("native") or {}).get("phase") if isinstance(snapshot, dict) else None},
        "operation": arm.get("operation"),
        "page": arm.get("page"),
        "input_sha256": arm.get("input_sha256"),
        "start_receipts": arm.get("receipts") or {},
        "then": arm.get("then"),
        "on_return": arm.get("on_return"),
        "rows": {"watch": w["id"]},
        "previous_job": {"reference": None, "basis": "not established in this piece"},
        "digest": {"owner": "engine sb_digest", "program": program},
        "observations": [{"basis": "unavailable: not measured in this piece"}],
        "policy": policy,
    }


def _settle_route(sb, store: Store, row: dict, act, w: dict, *, now=None) -> str:
    """A dead routing child's settlement, judged from the row's own receipts (contract §6.11): an episode already
    handled, fired, re-armed or waking stays so; an owned episode is settled by checking the same ownership
    predicate against the store, never a default delivery. A durable provider claim is rediscovered before a
    claimed episode re-routes under fresh policy, retaining its original snapshot, clock and id. A claimed episode
    with no snapshot yields its claim once; and a child interrupted around its lane-2
    send settles by the durable Door identity (``_settle_route_delivery``), never a fresh send."""
    episode = w.get("episode") or {}
    state = episode.get("state")
    if state == "owned":
        holds, why = owned_return(store, (episode.get("owner") or {}).get("action"), w.get("program"),
                                  w["id"], episode.get("return_id"))
        if holds:
            return _close(store, row, act, "done", {"settled": "owned", "owner": episode.get("owner")}, now=now)
        _save_episode(store, w["id"], {**episode, "state": None})   # its owner no longer holds it
        return _close(store, row, act, "done",
                      {"settled": "its owned action no longer holds this return; the episode re-routes", "why": why},
                      now=now)
    if state in ("handled", "fired", "rearmed", "waking"):
        return _close(store, row, act, "done", {"settled": state}, now=now)
    owner = _durable_owner(store, w, episode)
    if owner is not None:
        _save_episode(store, w["id"], {**episode, "state": "owned", "owner": {"action": owner["action"]},
                                       "boundary": owner, "hold": None})
        return _close(store, row, act, "done", {"boundary": owner}, now=now)
    if not episode.get("snapshot"):
        watches.update(store, w["id"], episode={"state": None})   # its claim yields: the next event re-routes
        return _close(store, row, act, "done", {"settled": "its claim yielded; the episode re-routes"}, now=now)
    if state == "routing":
        return _settle_route_delivery(sb, store, row, act, w, episode, now=now)
    if state == "claimed":
        # its snapshot is durable but the child died before the boundary: this settlement re-routes it in place,
        # so the episode is never stranded between its claim and its route
        return route_action(store, row, act, now=now, settle=False)
    return _close(store, row, act, "done", {"settled": "its snapshot is persisted; the next pass routes it"},
                  now=now)


def _settle_route_delivery(sb, store: Store, row: dict, act, w: dict, episode: dict, *, now=None) -> str:
    """The lane-2 send interrupted (contract §7): settle by the durable Door identity, never a fresh send. The
    route's wake is the engine's ``wake`` action under its event and its ``return:`` rule, and the Door records the
    message's exact id in the once record before it sends — so: an intent holding a message id is reconciled by
    that same id, delivered or pending taking the digest and closing the watch, unknown or refused leaving the
    digest queued and the return pending, never re-sent; only when no wake intent exists at all (the child died
    before ``_wake``) may the route deliver, and then through that same key."""
    now = time.time() if now is None else now
    rule_tag = f"return:{row.get('rule')}"
    rows = store.read("SELECT * FROM sb_actions WHERE kind='wake' AND event IS ? AND rule=?",
                      (row.get("event"), rule_tag))
    wake = return_actions._view(rows[0]) if rows else None
    if wake is None:
        return _settle_route_send(sb, store, row, act, w, episode, None, now=now)
    with store.once(wake["key"]) as once:
        intent, outcome = once.intent, once.outcome
    if outcome is not None or (intent or {}).get("message_id"):
        return _settle_route_reconcile(sb, store, row, act, w, episode, wake, intent, now=now)
    return _settle_route_send(sb, store, row, act, w, episode, wake, now=now)


def _settle_route_reconcile(sb, store: Store, row: dict, act, w: dict, episode: dict, wake: dict, intent: dict,
                            *, now=None) -> str:
    """One wake intent: the Door reconciles it by its own message id (``receipt``), never a second message."""
    now = time.time() if now is None else now
    receipt = sb.seats.door.receipt(wake["key"])
    state = receipt.state if receipt is not None else ((wake.get("receipt") or {}).get("state"))
    if state in ("delivered", "pending"):
        _take_attached(store, w.get("program"), wake["key"], intent)
        watches.close_row(store, w["id"], now=now)
        return _close(store, row, act, "done",
                      {"settled": f"its notice is out under {(intent or {}).get('message_id')}", "receipt": state},
                      now=now)
    watches.update(store, w["id"], episode={**episode, "state": "waking", "delivery": {"receipt": state}})
    return _close(store, row, act, "done",
                  {"settled": f"its wake is {state or 'unknown'}: the digest stays queued, the return stays "
                              f"pending, nothing was re-sent", "receipt": state}, now=now)


def _settle_route_send(sb, store: Store, row: dict, act, w: dict, episode: dict, wake: dict | None, *,
                       now=None) -> str:
    """No wake intent ever existed (or its row was intended but the Door never took it): the route delivers now,
    through that same key — the existing row carried forward when there is one, never a second key."""
    now = time.time() if now is None else now
    route = episode.get("boundary") or {}
    text = f"{w.get('target')} returned: {route.get('reason')}."
    program = w.get("program")
    state, delivered = None, False
    if wake is not None and wake["state"] == "intended":
        try:
            view = sb.meta.program(program, fresh=True)
        except Exception as error:  # noqa: BLE001 — the registry itself unread: UNKNOWN, never a death
            return _close(store, row, act, "done", {"settled": f"its registry could not be read "
                                                              f"({type(error).__name__})"}, now=now)
        current, why = acting_conductor(view)
        if not current:
            return _close(store, row, act, "done", {"settled": f"its delivery holds ({why})"}, now=now)
        message, taken = sb.digest.attach(current["session"], text, program=program)
        got = actions.wake(store, sb.seats.door, wake, current["session"], message, now=now)
        state = (got.get("receipt") or {}).get("state")
        taken(state, wake["key"])
    else:
        got_delivery = deliver(sb, program, text, watch_id=w["id"], event=row.get("event"),
                               rule=f"return:{row.get('rule')}", now=now)
        if "delivered" in got_delivery:
            state, delivered = ((got_delivery.get("wake") or {}).get("receipt") or {}).get("state"), True
        else:
            return _close(store, row, act, "done",
                          {"settled": f"its delivery holds ({got_delivery.get('held') or got_delivery.get('refused')})"},
                          now=now)
    if delivered or state in ("delivered", "pending"):
        watches.close_row(store, w["id"], now=now)
        return _close(store, row, act, "done",
                      {"settled": "its notice was delivered once, later, under the same key", "receipt": state},
                      now=now)
    return _close(store, row, act, "done",
                  {"settled": f"its wake is {state}: the digest stays queued, the return stays pending",
                   "receipt": state}, now=now)


def _take_attached(store: Store, program: str, key: str, intent: dict | None) -> int:
    """The digest lines that rode an interrupted message, taken under its key: the Door's once intent holds the
    exact message the session was sent, so a line is taken only when its own text is in that message — lines a
    later return queued stay queued for the next message."""
    message = (intent or {}).get("message") or ""
    if not message:
        return 0
    mine = digest.queued(store, program)
    ids = [r["id"] for r in mine if r["text"] and r["text"] in message]
    if not ids:
        return 0
    with store.write("sb") as tx:
        marks = ",".join("?" * len(ids))
        return tx.execute(f"UPDATE sb_digest SET taken_key=?, taken_at=? WHERE taken_key IS NULL AND id IN ({marks})",
                          (str(key), time.time(), *ids)).rowcount


def _close(store: Store, row: dict, act, state: str, evidence: dict, *, now=None) -> str:
    """The child's own outcome: the once key's outcome and the action row's finish, in one place."""
    now = time.time() if now is None else now
    claim = ((row.get("evidence") or {}) or {}).get("claim")
    if act.outcome is None:
        act.done(state, evidence)
    actions.finish(store, row, state, receipt=evidence,
                   evidence={**({"claim": claim} if claim else {}), **evidence}, now=now)
    return f"{row.get('kind')} {row.get('id')}: {state}"


# @beacon[
#   id=engine-sb@return_start_action,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=U2's armed-start child (contract YTGG90 §6.11): the one starter is the engine's own actions.start_seat with its exact OC_SB_COMMITMENT, run here in the child — never in the pass; a dead child's row is settled by that same owner's reconciliation — a recorded fresh quick start's first input is finished or classified first through oc_seat.finish_first_input (sent/delivered/pending/acknowledged/accepted adopts; uncertain/withheld is attention, told once; SystemExit/SeatError/read-error sent nothing and keeps the identity pending) — a session adopted, none recorded failed, an unreadable socket pending, never started a second time. runner/sessions_on (tests) replace the native boundaries.,
# ]
def start_action(store: Store, row: dict, act, *, now=None, settle: bool = False, runner=None,
                 sessions_on=None) -> str:
    """A U2 commitment's start, in the child: ``actions.start_seat`` with its exact ``OC_SB_COMMITMENT``."""
    cid = row.get("commitment")
    c = commitments.get(store, cid) if cid else None
    if c is None:
        return _close(store, row, act, "failed", {"why": f"its commitment {cid} is gone"}, now=now)
    if settle:
        return _settle_start(store, row, act, c, sessions_on=sessions_on, now=now)
    start = actions.intend(store, "start_seat", event=None, commitment=c["id"], program=c["program"],
                           target=f"[ap:{c['socket']}]", now=now)
    if start is None:
        return _settle_start(store, row, act, c, sessions_on=sessions_on, now=now)   # a dead child's intent: settle
    try:
        got = actions.start_seat(store, return_actions._view(store.read(
            "SELECT * FROM sb_actions WHERE id=?", (start["id"],))[0]), c,
            sessions_on=sessions_on, runner=runner, now=now)
    except Exception as error:  # noqa: BLE001 — an intent already recorded by a dead child: reconcile, never re-run
        return _settle_start(store, row, act, c, sessions_on=sessions_on, now=now,
                             why=f"{type(error).__name__}: {error}")
    state = {"done": "done", "failed": "failed"}.get(got["state"], "intended")
    if state == "intended":
        return _close(store, row, act, "done", {"start": got["key"], "outcome": "unknown"}, now=now)
    return _close(store, row, act, state, {"start": got["key"], **(got.get("evidence") or {})}, now=now)


def _settle_start(store: Store, row: dict, act, c: dict, *, sessions_on=None, now=None, why: str = "") -> str:
    """A dead start child's settlement, through the one starter's own reconciliation (contract §6.11; the native
    first-input owner IJ0E1A): a session on its socket is adopted; none is recorded failed, never started again; a
    socket that cannot be listed whole stays pending for the next pass. For a recorded fresh quick start (a COMMITMENT whose command is ``seat.quick``) the
    known session's first input is finished first through ``oc_seat.finish_first_input`` — the one native entry
    ([ap:IJ0E1A]), in this settle child only: ``sent`` True or a delivered · pending · acknowledged · accepted
    receipt adopts; ``uncertain`` or ``withheld`` is attention, the Conductor told once with the receipt, never an
    adoption; ``SystemExit``, ``SeatError`` or a read error sent nothing, and the identity is kept, pending and
    exposed. Any other start keeps today's adoption with its acceptance qualified."""
    start = actions.start_of(store, c["id"])
    if start is not None and start["state"] not in ("intended", "would"):
        return _close(store, row, act, "done", {"start": start["key"], **(start.get("evidence") or {})}, now=now)
    key = start["key"] if start is not None else f"sb:start_seat:-:{c['id']}"
    command = c.get("command") or []
    sessions_on = sessions_on or (lambda socket: actions._sessions_on(socket, proof=True))
    sessions = None
    if sessions_on is not None:
        try:
            sessions = sessions_on(f"[ap:{c['socket']}]")
        except Exception as error:  # noqa: BLE001 — an unreadable socket proves nothing: the intent waits
            return _close(store, row, act, "done", {"start": key, "outcome": "pending",
                                                    "why": f"{type(error).__name__}: {error}"}, now=now)
    first = None
    if sessions and (command or [""])[0] == "quick":
        known = sessions[0]
        first = _classify_first_input(store, c, known, now=now)
        if first is not None and first.get("nothing_sent"):
            return _close(store, row, act, "done",
                          {"start": key, "outcome": "pending", "identity": known, "first_input": first,
                           "why": "its first input sent nothing: the identity is kept, pending and exposed"},
                          now=now)
    if first is not None and first.get("attention"):
        sb = _child_board(store)
        got = deliver(sb, c["program"], f"the started session {first.get('session')} on [ap:{c['socket']}] is "
                                        f"adopted, but its recorded first input is unproved ({first.get('state')}); "
                                        f"receipt: {json.dumps(first.get('receipt') or {})[:200]}. Nothing was "
                                        f"resent and nothing was replaced.",
                      event=None, rule=f"return:{c['label']}", now=now, fresh=True)
        said_notice = ("its Conductor was told once, with the receipt"
                       if "delivered" in got else f"its notice held ({got.get('held') or got.get('refused')})")
        return _close(store, row, act, "done",
                      {"start": key, "outcome": "pending", "identity": first.get("session"), "first_input": first,
                       "notice": said_notice}, now=now)
    if sessions and first is None:
        first = {"qualified": "its first-input acceptance is unproved (no finished first-input classification)"}
    try:
        said = actions.settle_start(store, key, sessions_on=sessions_on, now=now)
    except Exception as error:  # noqa: BLE001 — an unreadable socket proves nothing: the intent waits
        return _close(store, row, act, "done", {"start": key, "outcome": "pending",
                                                "why": f"{type(error).__name__}: {error}"}, now=now)
    state = "done" if "done" in said else "failed"
    evidence = {"start": key, "settled": said, **({"first_input": first} if first else {}),
                **({"why": why} if why else {})}
    return _close(store, row, act, state, evidence, now=now)


def _classify_first_input(store: Store, c: dict, known: str, *, now=None) -> dict | None:
    """The recorded fresh quick start's first input, finished or classified through the one native entry
    (``oc_seat.finish_first_input``), here in the settle child only → its exact classification, or None when this
    start has no first-input record to finish (any other start keeps its acceptance qualified)."""
    import oc_seat
    try:
        if not oc_seat.first_input_path(known).is_file():
            return {"qualified": f"no first-input record for {known}: its acceptance is unproved"}
    except Exception:  # noqa: BLE001 — an unreadable record is a qualified absence, never an adoption
        return {"qualified": f"its first-input record could not be read: its acceptance is unproved"}
    try:
        got = oc_seat.finish_first_input(known, out=lambda *_: None)
    except (SystemExit, Exception) as error:  # noqa: BLE001 — nothing was sent: keep today's retain-and-expose
        why = error if isinstance(error, SystemExit) else f"{type(error).__name__}: {error}"
        return {"nothing_sent": " ".join(str(why).split())[:200], "session": known}
    state = got.get("state")
    if got.get("sent") or state in ("delivered", "pending", "acknowledged", "accepted"):
        return {"sent": bool(got.get("sent")), "state": state, "session": known,
                "receipt": {"message_id": got.get("message_id")}}
    return {"attention": True, "state": state, "session": known,   # uncertain or withheld: attention, never adoption
            "receipt": {"message_id": got.get("message_id")}}


# @beacon[
#   id=engine-sb@return_page_action,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=U2's PAGE child (contract YTGG90 §§6.3, 6.11): the stored U1 operation invoked ONCE through its own executor - never its start separately; each fan-out job's P9 identity reaches the launcher boundary as its own OC_SB_COMMITMENT, and one start_seat row per job (tagged page:operation:job) is intended first, so the engine's automatic-start counter sees them; a dead child's settlement re-invokes the SAME operation through execute_step — U1 resumes from its own journal, completed effects never run again — and every per-job start row is finished from U1's own per-job receipt: a running start with its native id is done with that id, a definite refusal is failed with one owned lane-2 notice, an unknown start stays pending with its identity, never replaced. run_operation (tests) replaces the U1 call.,
# ]
def page_action(store: Store, row: dict, act, *, now=None, settle: bool = False, run_operation=None) -> str:
    """The stored U1 operation, once, with its per-job P9 identities and per-job start rows; a dead child's
    settlement re-invokes the same operation and finishes its per-job rows from U1's own receipts."""
    tag = str(row.get("rule") or "")
    operation = tag[len("page:"):] if tag.startswith("page:") else None
    program = row.get("program")
    arms, labels = _page_arms(store, program, operation)
    if settle:
        page = ((row.get("evidence") or {}).get("process") or {}).get("page") or \
            (next(iter(arms.values()), None) or {}).get("page")
        started = _started_rows(store, operation)
        if run_operation is not None:
            receipt = run_operation(page, {"commitment_labels": labels, "jobs": started})
        else:
            try:
                receipt = _invoke_operation(store, page, labels)   # the SAME operation, resumed from U1's journal
            except Exception as error:  # noqa: BLE001 — U1's journal keeps its state; this settle closes, visibly
                return _close(store, row, act, "done",
                              {"settled": f"its operation could not be resumed ({type(error).__name__}: "
                                          f"{' '.join(str(error).split())[:160]})", "operation": operation}, now=now)
        _finish_page_jobs(store, row, act, started, receipt, program=program, now=now)
        return _close(store, row, act, "done", {"settled": "the same U1 operation re-invoked from its journal",
                                                "operation": operation, "jobs": started,
                                                "operation_receipt": _receipt_line(receipt)}, now=now)
    evidence = row.get("evidence") or {}
    page = (evidence.get("process") or {}).get("page")
    arm = next(iter(arms.values()), None)
    page = page or (arm or {}).get("page")
    if not page:
        return _close(store, row, act, "failed", {"why": f"no armed page names operation {operation}"}, now=now)
    # the per-job P9 identities: every armed target socket's return_start commitment, and one start row per job
    job_sockets = {}
    for record in arms.values():
        t = record.get("target") or {}
        if t.get("socket"):
            job_sockets[t.get("job")] = t["socket"]
    started = []
    for job, socket in sorted(job_sockets.items()):
        start = actions.intend(store, "start_seat", event=None, rule=f"page:{operation}:{job}", program=program,
                               target=str(socket), now=now)
        if start is not None:
            return_actions.intend_once(store, start)
            started.append({"job": job, "start": start["key"], "label": labels.get(job)})
    said = f"page {operation}: {len(started)} job(s) claimed"
    if run_operation is not None:
        receipt = run_operation(page, {"commitment_labels": labels, "jobs": started})
        _finish_page_jobs(store, row, act, started, receipt, program=program, now=now)
        return _close(store, row, act, "done", {"operation": operation, "page": page, "jobs": started,
                                                "labels": labels, "receipt": receipt}, now=now)
    try:
        receipt = _invoke_operation(store, page, labels)
    except Exception as error:  # noqa: BLE001 — U1's own receipts keep the effects; the action records the failure
        return _close(store, row, act, "failed", {"operation": operation, "page": page, "jobs": started,
                                                  "why": f"{type(error).__name__}: {error}"[:300]}, now=now)
    _finish_page_jobs(store, row, act, started, receipt, program=program, now=now)
    return _close(store, row, act, "done", {"operation": operation, "page": page, "jobs": started,
                                            "labels": labels, "operation_receipt": _receipt_line(receipt)}, now=now)


def _page_arms(store: Store, program: str, operation: str | None) -> tuple[dict, dict]:
    """The armed records naming this operation, and each job's P9 identity: its socket's armed commitment's label."""
    arms, labels = {}, {}
    for r in store.read("SELECT * FROM sb_watches WHERE rule=?", (RETURN_WATCH_RULE,)):
        w = watches.view(r)                      # closed rows too: the fired watch keeps its armed records
        for key, record in (w.get("return_arms") or {}).items():
            if record.get("operation") == operation and record.get("page"):
                arms[key] = record
    for record in arms.values():
        t = record.get("target") or {}
        if t.get("socket"):
            armed = commitments.armed_on(store, t["socket"])
            if armed is not None and armed.get("rule") in tuple(RETURN_COMMITMENT_RULES) + ("author_to_worker",):
                labels[t.get("job")] = armed["label"]
    return arms, labels


def _invoke_operation(store: Store, page: str, labels: dict) -> dict:
    """The real U1 executor over its own runtime: the Workflowy client and the runtime are the imports inside this
    call, so a test replaces them without touching U1; the operation resumes from its own journal — completed
    effects never run again."""
    import asyncio
    from conductor_bookkeeping import BookkeepingRuntime, execute_step
    from oc_seal import SealClient as Workflowy

    async def go():
        async with Workflowy() as wf:
            runtime = BookkeepingRuntime(wf)
            runtime.commitment_labels = labels
            return await execute_step(page, runtime=runtime)
    return asyncio.run(go())


def _started_rows(store: Store, operation: str | None) -> list[dict]:
    """The per-job start rows already intended for this operation (its child claimed them before its effects)."""
    rows = store.read("SELECT * FROM sb_actions WHERE kind='start_seat' AND rule LIKE ? ORDER BY id",
                      (f"page:{operation}:%",))
    return [{"job": (return_actions._view(r).get("rule") or "").split(":")[-1], "start": r["key"], "row_id": r["id"]}
            for r in rows]


def _receipt_line(receipt) -> str:
    """One factual line of U1's own operation receipt — never a copy of its journal."""
    if isinstance(receipt, dict):
        return f"outcome {receipt.get('outcome')}: {str(receipt.get('next'))[:200]}"
    return str(receipt)[:300]


def _finish_page_jobs(store: Store, row: dict, act, started: list, receipt, *, program=None, now=None) -> list[str]:
    """Each per-job ``start_seat`` row is finished from U1's own per-job start receipt (never a guessed refusal
    from an exit code or output text): ``running`` with its native id is done with that id; ``failed`` is a
    definite refusal — its row failed and one owned lane-2 notice; anything else is unproved — the row stays
    pending with its identity, never replaced. A job U1 started with no row is recorded now, for the counter."""
    now = time.time() if now is None else now
    by_key = {job.get("job"): job for job in started or []}
    receipts = (receipt or {}).get("starts") or {} if isinstance(receipt, dict) else {}
    said = []
    base_tag = str(row.get("rule") or "")
    for job, job_receipt in sorted(receipts.items()):
        if not isinstance(job_receipt, dict):
            continue
        held = by_key.get(job)
        if held is None:                       # started while no row existed: record it now, for the counter
            fresh = actions.intend(store, "start_seat", event=None, rule=f"{base_tag}:{job}", program=program,
                                   target=str(job_receipt.get("target") or job), now=now)
            if fresh is None:
                continue
            return_actions.intend_once(store, fresh)
            held = {"job": job, "start": fresh["key"], "row_id": fresh["id"]}
        rows = store.read("SELECT * FROM sb_actions WHERE key=?", (held["start"],))
        if not rows:
            continue
        fresh = return_actions._view(rows[0])
        if fresh["state"] != "intended":
            continue                                   # already finished: never finished twice
        status, target = job_receipt.get("status"), job_receipt.get("target")
        with store.once(held["start"]) as job_act:
            if status == "running" and target:
                job_act.done("done", {"target": target, "status": status})
                actions.finish(store, fresh, "done", evidence={"target": target, "status": status}, now=now)
                said.append(f"{held['start']}: done with its native id {target}")
            elif status == "failed":
                why = job_receipt.get("error") or "the prepared start was definitely refused"
                job_act.done("failed", {"status": status, "why": why})
                actions.finish(store, fresh, "failed", evidence={"status": status, "why": why}, now=now)
                sb = _child_board(store)
                got = deliver(sb, program, f"a PAGE job's prepared start was refused ({job}); nothing was started "
                                           f"for it and nothing was replaced: "
                                           f"{' '.join(str(why).split())[:160]}",
                              watch_id=None, event=None, rule=f"return:{base_tag}:{job}", now=now, fresh=True)
                said.append(f"{held['start']}: failed; "
                            + ("its Conductor told once" if "delivered" in got else "its notice held"))
            else:
                job_act.done("done", {"outcome": "unknown", "receipt": job_receipt})  # the settler's loop ends;
                actions.finish(store, fresh, "intended",                                 # the row stays pending
                               evidence={"outcome": "unknown", "receipt": job_receipt}, now=now)
                said.append(f"{held['start']}: unproved ({status}); it stays pending with its identity")
    return said
