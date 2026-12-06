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
  no side effects, before any provider is resolved or imported. ``LANE3_PROVIDER`` — the one code-owned slot, naming
  U3's fork lane (``engine.switchboard.conductor_forks:ForkLane``, U3 P3); ``lane3_provider`` — its resolver, run only
  in the action child, only at the no-rule boundary, only after explicit off is ruled out.

The pass reads only the store and /proc; every fresh Workflowy read, native turn-end read and policy read runs in a
child. No file outside ``engine/`` reaches the store; outside scripts use ``oc.sh switchboard``.
"""
from __future__ import annotations

import hashlib
import re
import time
from datetime import datetime
from pathlib import Path

from ..meta.rules import ConductorStatus, acting_conductor, conductor_now
from ..store import Store
from . import actions, checks, commitments, digest, return_actions, watches
from conductor_return_rules import ReturnRuleError, extract_outcome, match_rule, parse_then, compile_then_start

import json

RETURN_WATCH_RULE = "return_route"        # an adopted return watch on one target (never the ordinary doorbell's)
RETURN_COMMITMENT_RULES = tuple(return_actions.RETURN_COMMITMENT_RULES)   # U2's armed-start rule(s)
RETURN_TIMER_RULES = ("return_clock",)    # U2's scheduled-clock timer rule(s)
EVENTS = ("seat.ended", "leg.changed", "conductor.seated", "action.done")   # the return_route rule's kinds (§6.11)

LANE3_PROVIDER: str | None = "engine.switchboard.conductor_forks:ForkLane"
                                    # U3's slot (contract §6.10; U3 lock 1AJIEE §5.1): the "module:Class" path U3 P3
                                    # installs. No config file, table, registry, daemon or adoption record of its own;
                                    # explicit off never resolves it, and only an adopted program's return reaches it.

# Test seams (production leaves every one None): the child builds its own board and readers; a test monkeypatches the
# module attribute, never an environment variable or a production switch.
BOARD = None            # store → the child's Switchboard (defaults: the live Seats and Meta on that store)
TURN_END = None         # session → a ``seat_turn.TurnEnd`` (defaults: ``seat_turn.turn_end``)
NOTE_READER = None      # handle → the note text (defaults: the checks' reader)
POLICY_READER = None    # program → the policy mapping (defaults: U1's own lookup, conductor_bookkeeping._context)
PROVIDER_LOADER = None  # switchboard → the lane-3 provider or None (defaults: ``lane3_provider``)
OBSERVATION_FILE = None  # program → the program's returns.jsonl path (defaults: U1's OperationJournal convention
                         # under HOME, §6.12); tests monkeypatch the module attribute, never HOME, never an env var

_CORE = re.compile(r"\[?ap:([A-Za-z0-9]+)?]")


def _core(handle) -> str | None:
    m = _CORE.search(str(handle or ""))
    return m.group(1).upper() if m else None


def observation_file_for(program: str) -> str | None:
    """The program's projection path (contract §6.12), exactly U1's OperationJournal convention —
    ``~/.local/state/opencode-companion/conductor-bookkeeping/<CORE>/returns.jsonl``, CORE the program's raw
    ``[ap:…]`` name as U1's own reader captures it. ``OBSERVATION_FILE`` (tests) replaces it; a program with no
    core publishes nothing and keeps a named gap."""
    if OBSERVATION_FILE is not None:
        return OBSERVATION_FILE(program)
    m = re.search(r"\[ap:([A-Za-z0-9]+)\]", str(program or ""))
    if m is None:
        return None
    return str(Path.home() / ".local/state/opencode-companion/conductor-bookkeeping" / m.group(1)
               / "returns.jsonl")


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


def _same_clock_plan(stored: dict, item: dict) -> bool:
    """Whether a stored schedule item and a new one carry the same authored plan (contract §6.8): the instant's
    text, the action, the operation and the rule id — never the claim state, which stays whatever it is."""
    for field in ("at_text", "at", "action", "operation", "rule_id"):
        a, b = (stored or {}).get(field), (item or {}).get(field)
        if a is None and b is None:
            continue
        if a != b:
            return False
    return True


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
#   comment=U2's return lanes on one board (contract YTGG90 §§5.1, 6.8, 6.11): arm() and custody updates merge inside the existing short Store transaction, and an authored after:{at} rule is stored once per rule as a waiting schedule item (a start's commitment armed with no after-session, never in the arm record's commitments map). event() records a later armed completion beside a busy route or another candidate in the same return_episodes history; the child compares its witness before promotion. The existing pass dispatches retained claims, notices and due scheduled items through their original children, with no new queue or poller; an item that cannot run is one visible lane-2 notice. An arm racing closure joins a live watch or opens its successor; a watch holding a waiting item stays open. Native and Workflowy I/O stay outside custody transactions.,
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
        """Open or join the live watch and merge its arm in one short existing Store transaction."""
        t = target or {}
        kind = t.get("kind", "seat")
        session, series, socket = t.get("session"), t.get("series"), t.get("socket")
        target_name = series or session or socket or f"job:{t.get('job')}"
        owner = f"conductor:{program}"
        with self.store.write("sb"):
            w = watches.open_row(self.store, target=str(target_name), program=program, owner=owner,
                                 mode="deliver" if self.sb.opted_in(program) else "mirror", by=by,
                                 rule=RETURN_WATCH_RULE, now=now)
            arms = dict(w.get("return_arms") or {})
            existing = arms.get(key)
            if existing is not None:
                fields = ("operation", "input_sha256", "max_s", "target", "then", "on_return")
                if any(existing.get(field) != record.get(field) for field in fields):
                    raise ReturnRuleError("The same arming identity has a different request.",
                                          code="input_conflict", field=f"return_arm.{key}")
                record = existing
            arms[key] = record
            watches.update(self.store, w["id"], return_arms=arms,
                           return_target=(w.get("return_target") if w.get("episode") else None) or {
                               "kind": kind, "session": session, "series": series, "socket": socket,
                               "job": t.get("job"), "input_id": t.get("input_id")})
        return {"watch": w["id"], "watches": [w["id"]], "record": record, "program": program}

    def _commit_then(self, made: dict, *, by: str, now: float) -> dict:
        """One target's authored starts as commitments and its authored clock rules as stored schedule items, after
        every arm record of the request is written: a ``job:KEY`` or ``wait:KEY`` after resolves its own watch; a
        ``rule:ID`` after waits for its producing start (its commitment when that start is established, never before
        its id exists); an ``after: {at}`` rule is stored once per authored rule (contract §6.8), a start's
        commitment kept out of the arm record's commitments map so a matched return can never fire it."""
        record, program = made["record"], made["program"]
        commitment_map, pending, clock_commitments = {}, {}, []
        for rule in record["then"].get("rules") or []:
            if rule["after"].get("kind") == "clock":
                if rule["action"]["kind"] in ("page", "start"):
                    cid = self._schedule_authored_clock(program, record, rule, by=by, now=now)
                    if cid is not None:
                        clock_commitments.append(cid)
                continue          # a clock rule of action none/wake/rearm keeps today's behaviour: never scheduled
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
            cid = self._commit_start(program, rule, after=after_session, by=by, now=now)
            commitment_map[rule["id"]] = cid
        if commitment_map or pending:
            self._merge_arm(record, commitments=commitment_map, pending=pending)
        return {"commitments": [*commitment_map.values(), *clock_commitments],
                "commitment_map": commitment_map}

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
        """Merge this arm's fields against committed custody, without replacing another writer's arms."""
        key = f"{record['operation']}:{record['label']}"
        with self.store.write("sb"):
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

    def _schedule_authored_clock(self, program: str, record: dict, rule: dict, *, by: str, now: float) -> int | None:
        """One authored clock rule's stored schedule item (contract §6.8): the instant beside its authored text, and
        the plan its execution needs — its page or socket, the arming operation, its rule id and arm key — one item
        per authored rule, never per target. A start kind is armed first through the existing owners (its
        ``return_start`` commitment with no after-session); its id rides the item and the arm's returned list, never
        the arm record's commitments map."""
        action = rule["action"]
        at_text = rule["after"]["at"]
        at = datetime.fromisoformat(at_text.replace("Z", "+00:00")).timestamp()
        operation, label, rule_id = record["operation"], record["label"], rule["id"]
        key = "at-" + hashlib.sha256(json.dumps([operation, rule_id]).encode()).hexdigest()[:16]
        commitment = None
        if action["kind"] == "start":
            commitment = self._commit_start(program, rule, after=None, by=by, now=now)
            plan_action = {"kind": "start", "socket": action["socket"]}
        else:
            plan_action = {"kind": "page", "page": action["page"]}
        item = {"at": at, "at_text": at_text, "action": plan_action, "operation": operation, "label": label,
                "arm_key": f"{operation}:{label}", "rule_id": rule_id, "target": record.get("target"),
                "state": "waiting"}
        if commitment is not None:
            item["commitment"] = commitment
        self.schedule(program, key, item, now=now)
        return commitment

    def schedule(self, program: str, key: str, item: dict, *, now: float | None = None) -> dict:
        """One scheduled clock start, stored on the program's return watch (contract §6.8): the instant, its claim
        state and its action — once per key, insert-if-absent across every watch of the program, closed rows
        included, so a fan-out's second target and a re-arm adopt the stored item and never reset a fired or failed
        one; a different plan under the same key is an input conflict. A past instant is due on the next pass;
        restarting fires the same key once."""
        rows = self.store.read("SELECT * FROM sb_watches WHERE rule=?", (RETURN_WATCH_RULE,))
        with self.store.write("sb"):
            for r in rows:
                w = watches.view(r)
                if _core(w.get("program")) != _core(program):
                    continue
                existing = (w.get("scheduled") or {}).get(key)
                if existing is None:
                    continue
                if not _same_clock_plan(existing, item):
                    rule_field = f"then.rules[{(item or {}).get('rule_id') or key}].after.at"
                    raise ReturnRuleError(
                        f"{program}'s clock rule {(item or {}).get('rule_id') or key} is already scheduled with a "
                        "different plan; the same clock identity adopts only an identical plan.",
                        code="input_conflict", field=rule_field)
                return {**w, "scheduled": dict(w.get("scheduled") or {})}
            live = [watches.view(r) for r in rows if watches.view(r).get("state") != "closed"
                    and _core(watches.view(r).get("program")) == _core(program)]
            target = next(iter(live), None)
            if target is None:
                raise ReturnRuleError(f"{program} holds no return watch to schedule on; arm its targets first.",
                                      code="missing_reference", field="after.at")
            scheduled = dict(target.get("scheduled") or {})
            scheduled[key] = {**item, "state": "waiting", "armed_at": time.time() if now is None else now}
            return watches.update(self.store, target["id"], scheduled=scheduled)

    # -- the event routing (the pass; store and /proc only)

    def event(self, w: dict, e: dict, now: float, world: dict) -> list[str]:
        """Retain each authored input's claim, even while another route or candidate is busy.

        The claim and action row are recorded against committed custody in one short sb transaction. Meta carries
        no input generation: only the child compares native witnesses. No spawn or native read runs in that write.
        """
        with self.store.write("sb"):
            rows = self.store.read("SELECT * FROM sb_watches WHERE id=?", (w["id"],))
            if not rows:
                return []
            w = watches.view(rows[0])
            if w.get("state") == "closed" or (w.get("return_target") or {}).get("kind") == "relay":
                return []
            episode = w.get("episode") or {}
            records = _episode_records(w)
            arm_keys = list(w.get("return_arms") or {})
            candidate = bool(episode.get("route_action") and episode.get("state") != "rearmed")
            if episode.get("event") == e["id"] or any(old.get("event") == e["id"] for old in records.values()) \
                    or (e.get("kind") == "action.done" and episode.get("state") in ("owned", "waking")):
                return []
            if candidate:
                consumed = {key for old in records.values()
                            for key in old.get("arm_keys", [])}
                arm_keys = [key for key in arm_keys if key not in consumed]
                if not arm_keys:
                    return []
            # The pass may group the already authored input ids, but never decide which native witness returned.
            # An arm added before the first event must not be consumed by another arm's earlier completion.
            if arm_keys:
                arms = w.get("return_arms") or {}
                first = min(arm_keys, key=lambda key: (arms[key].get("armed_at") or 0, key))
                input_id = (arms[first].get("target") or {}).get("input_id")
                arm_keys = [key for key in arm_keys if (arms[key].get("target") or {}).get("input_id") == input_id]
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
                _save_episode(self.store, w["id"], {**claimed, "candidate": True,
                                                     "candidate_of": episode.get("route_action")})
            else:
                _save_episode(self.store, w["id"], claimed, promote=True)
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
        the pending once keys, the program's queued lines, and the observation projection's unpublished values and
        named gaps (§6.12)."""
        core = _core(program)
        rows = [w for w in watches.live(self.store)
                if w.get("rule") == RETURN_WATCH_RULE and (not core or _core(w.get("program")) == core)]
        acts = [{k: r[k] for k in ("id", "kind", "event", "commitment", "rule", "program", "target", "key", "state",
                                   "would", "intended_at", "done_at")}
                for r in self.store.read("SELECT * FROM sb_actions WHERE kind IN "
                                         "('route_return','run_page','run_return_start','prepare_message',"
                                         "'fork_return') "
                                         "ORDER BY id DESC LIMIT 50")]
        pending = [dict(r) for r in self.store.read("SELECT key, intent_at FROM engine_once WHERE outcome IS NULL "
                                                    "AND key LIKE 'sb:%' ORDER BY intent_at LIMIT 50")]
        return {"watches": rows, "actions": acts, "pending": pending, "digest": digest.queued(self.store, program),
                "due": due_items(self.store, program, time.time()),
                "observations": self._observation_status(core)}

    def _observation_status(self, core) -> dict:
        """The observation projection's read-only view (contract §6.12): unpublished values and named gaps, over the
        program's return watches, closed rows included."""
        unpublished, gaps = [], []
        for r in self.store.read("SELECT * FROM sb_watches WHERE rule=?", (RETURN_WATCH_RULE,)):
            w = watches.view(r)
            if core and _core(w.get("program")) != core:
                continue
            for episode in _episode_records(w).values():
                obs = episode.get("observation") or {}
                if obs.get("gap"):
                    gaps.append({"program": w.get("program"), "return_id": episode.get("return_id"),
                                 "gap": obs["gap"]})
                elif isinstance(obs.get("value"), dict) and obs.get("published") is False:
                    unpublished.append({"program": w.get("program"),
                                        "return_id": obs["value"].get("return_id"), "error": obs.get("error")})
        return {"unpublished": unpublished, "gaps": gaps}

    # -- the pass part and the timer case

    def step(self, now: float, events: list[dict], world: dict | None = None) -> dict:
        """The pass's returns part (contract §6.11): retained claims and notices dispatch their original action's
        settlement through the existing owner, without a new key, timer, queue or native read. A relay
        target's SeriesStore is read here (never ``relay wait`` in the keeper): an active check or repair is running
        work, not a return; only its exposed stop or finished series is the external return; a dead owner's recovery
        routes to its Conductor, never ``relay start`` again."""
        said = []
        for w in watches.live(self.store):
            if w.get("rule") != RETURN_WATCH_RULE or watches.on_duty(w) or w.get("mode") != "deliver":
                continue
            episodes = _episode_records(w)
            for episode in episodes.values():
                if episode.get("hold") and episode.get("state") != "owned":
                    said += self._reroute_hold({**w, "episode": episode}, now)
                elif episode.get("candidate") or episode.get("state") == "claimed":
                    row = return_actions._row(self.store, episode.get("route_action") or 0, by_id=True)
                    evidence = (row or {}).get("evidence") or {}
                    # A recorded spawn or claim stays with the existing once settler. Repair only a dispatch gap
                    # here, not a second launch of an action the event reader already dispatched in this pass.
                    if row and row["state"] == "intended" and not evidence.get("spawn") \
                            and not evidence.get("claim"):
                        said += self._reroute_hold({**w, "episode": episode}, now)
            target = w.get("return_target") or {}
            if target.get("kind") == "relay" and target.get("series"):
                said += self._relay(w, target["series"], now, world or self.sb.world)
        return {"did": said, "errors": []}

    def _reroute_hold(self, w: dict, now: float) -> list[str]:
        """Retain its original once intent and dispatch that route, never a lifetime event=None replacement key."""
        episode = w.get("episode") or {}
        row = return_actions._row(self.store, episode.get("route_action") or 0, by_id=True)
        if row is None:
            rows = self.store.read("SELECT * FROM sb_actions WHERE kind='route_return' AND event IS ? AND rule=?",
                                   (episode.get("event"), f"watch:{w['id']}"))
            row = return_actions._view(rows[0]) if rows else None
        if row is None:
            return []
        return_actions.intend_once(self.store, row)
        return [return_actions.settle(self.store, row["key"], now=now, alive=self.sb.world.get("alive"),
                                      spawner=self.sb.world.get("spawn_action"))]

    def _relay(self, w: dict, series: str, now: float, world: dict) -> list[str]:
        """One relay target's observation (contract §6.11): the series' own state decides — an exposed stop or a
        finished series is the external return, once; running work (a check or a repair among them) is not a return;
        a dead owner routes its existing recovery to the Conductor. Only another authored arm may await a later
        terminal stop on an owned watch; its candidate retains the prior episode and original wake identity."""
        program = w.get("program")
        episode = w.get("episode") or {}
        if episode.get("state") in ("claimed", "routing") or w.get("pending_episode"):
            return []
        candidate = bool(episode.get("route_action"))
        arm_keys = list(w.get("return_arms") or {})
        if candidate:
            consumed = {key for old in [episode, *(w.get("return_episodes") or {}).values()]
                        for key in old.get("arm_keys", [])}
            arm_keys = [key for key in arm_keys if key not in consumed]
            if not arm_keys:
                return []                     # an owned one-shot wait is not a subscription to future relay stops
        try:
            state = (world.get("series_state") or _series_state)(series)
            alive = (world.get("series_owner_alive") or _series_owner_alive)(state)
        except Exception as error:  # noqa: BLE001 — an unreadable state decides nothing
            return [f"{program}: {series}'s state could not be read ({type(error).__name__}: "
                    f"{' '.join(str(error).split())[:120]}); nothing decided"]
        if not state:
            return []
        if state.get("outcome") and state.get("ended"):
            with self.store.write("sb"):
                w = watches.view(self.store.read("SELECT * FROM sb_watches WHERE id=?", (w["id"],))[0])
                episode = w.get("episode") or {}
                if w.get("state") == "closed" or episode.get("state") in ("claimed", "routing") \
                        or w.get("pending_episode"):
                    return []
                candidate = bool(episode.get("route_action"))
                arm_keys = list(w.get("return_arms") or {})
                if candidate:
                    consumed = {key for old in [episode, *(w.get("return_episodes") or {}).values()]
                                for key in old.get("arm_keys", [])}
                    arm_keys = [key for key in arm_keys if key not in consumed]
                    if not arm_keys or (state.get("outcome"), state.get("ended")) == (
                            episode.get("outcome"), episode.get("ended")):
                        return []
                rule = (f"watch:relay:{arm_keys[0]}:{state['ended']}:{w['id']}" if candidate else f"watch:{w['id']}")
                row = actions.intend(self.store, "route_return", event=None, rule=rule,
                                     program=program, target=str(w.get("target")), now=now)
                if row is None:
                    return []
                claimed = {"event": None, "claimed_at": now, "state": "claimed", "series": series,
                           "outcome": state.get("outcome"), "ended": state.get("ended"), "route_action": row["id"],
                           "arm_keys": arm_keys}
                if candidate:
                    _save_episode(self.store, w["id"], {**claimed, "candidate": True,
                                                         "candidate_of": episode.get("route_action")})
                else:
                    _save_episode(self.store, w["id"], claimed, promote=True)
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
        scheduled key, and every due item leaves ``waiting`` exactly once, in the pass that handles it, by a merge
        against committed custody. A page item intends its ``run_page`` child with its stored plan in the process
        evidence (the child executes the whole U1 operation, its per-job rows under the row's own tag); a start item
        fires through its stored commitment's own checks (an admission, cap or P9 failure reaches lane 2 with the
        failed check and receipt); an item that cannot run sends one lane-2 notice from the pass, exactly once —
        never a silent failed close and never the old queued line alone. No due item means no action child."""
        said = []
        for item in due_items(self.store, program, now):
            action = item.get("action") or {}
            kind = action.get("kind")
            key = item["key"]
            rule_id = item.get("rule_id") or "?"
            at_text = item.get("at_text") or str(item.get("at") or "?")
            if kind == "start":
                c = self._scheduled_commitment(item, action)
                if c is None:
                    self._scheduling_failed(item, "start", key, rule_id, at_text,
                                            f"its commitment {item.get('commitment')} is gone"
                                            if item.get("commitment") else
                                            "no armed return-start commitment on its socket",
                                            fired=fired, now=now)
                    continue
                said += self.fire_start(c, {"id": fired, "kind": "timer.fired"}, {"id": fired}, now, world)
                self._mark_scheduled(item, "fired", now=now)    # the commitment's later state is its owner's
                continue
            if kind == "page":
                if not action.get("page"):
                    self._scheduling_failed(item, "page", key, rule_id, at_text,
                                            "its stored plan names no page", fired=fired, now=now)
                    continue
                row = actions.intend(self.store, "run_page", event=None, rule=f"clock:{key}", program=program,
                                     target=str(item.get("target") or ""), now=now)
                self._mark_scheduled(item, "fired", now=now)    # exactly once, even when its child owns the key
                if row is None:
                    continue                                    # its child or the settler owns the key already
                row = return_actions.annotate(self.store, row["id"],
                                              process={"intent": "spawn", "scheduled": key,
                                                       "page": action.get("page"), "operation": item.get("operation"),
                                                       "rule": rule_id})
                if row is not None:
                    return_actions.intend_once(self.store, row)
                    self._spawn(row, now=now)
                    said.append(f"{program}: scheduled item {key} is due: its child took it")
                continue
            self._scheduling_failed(item, kind or "page", key, rule_id, at_text,
                                    f"the action kind {kind!r} is not a schedulable kind", fired=fired, now=now)
        return said

    def _scheduled_commitment(self, item: dict, action: dict):
        """A scheduled start item's armed return-start commitment (contract §6.8): its stored id first, the socket's
        armed arrangement as the direct-schedule fallback — armed, and a U2 return rule, or nothing."""
        cid = item.get("commitment")
        c = commitments.get(self.store, cid) if cid else None
        if c is not None and c.get("state") == "armed" and c.get("rule") in RETURN_COMMITMENT_RULES:
            return c
        held = commitments.armed_on(self.store, action.get("socket") or item.get("target"))
        if held is not None and held.get("rule") in RETURN_COMMITMENT_RULES:
            return held
        return None

    def _mark_scheduled(self, item: dict, state: str, *, now: float | None = None, **extra) -> bool:
        """One scheduled item leaves ``waiting`` exactly once (contract §6.8; Leg 9 custody): the merge rereads the
        committed watch row inside the short sb transaction and changes only that item's key — a fired or failed
        item is never touched again."""
        now = time.time() if now is None else now
        with self.store.write("sb"):
            scheduled = self._scheduled(item["watch"])
            current = (scheduled or {}).get(item["key"])
            if not scheduled or current is None or current.get("state") != "waiting":
                return False              # another pass handled it: never reset a fired or failed item
            mark = {**current, "state": state}
            if state == "fired":
                mark["fired_at"] = now
            mark.update(extra)
            scheduled[item["key"]] = mark
            watches.update(self.store, item["watch"], scheduled=scheduled)
            return True

    def _scheduling_failed(self, item: dict, kind: str, key: str, rule_id, at_text: str, check: str, *, fired,
                           now: float | None = None) -> None:
        """A due scheduled item that cannot run (contract §6.8): one lane-2 notice from the pass with the exact
        failure and receipt — the engine's indexed view, never a fresh read in it; undelivered, the line is held for
        the successor. The item is marked failed, so later passes add no notice, line or child for that key."""
        now = time.time() if now is None else now
        program = item.get("program")
        text = (f"{program}'s scheduled {kind} {key} (rule {rule_id}, due {at_text}) could not run: {check}. "
                "Nothing was started.")
        got = deliver(self.sb, program, text, event=fired, rule=f"return:clock:{key}", now=now, fresh=False)
        if "delivered" not in got:
            digest.add(self.store, program, text, held=True, now=now)   # never a lost notice: the successor's first
        self._mark_scheduled(item, "failed", now=now, why=check, notice=got)   # message carries it

    def _scheduled(self, watch_id: int) -> dict | None:
        rows = self.store.read("SELECT body FROM sb_watches WHERE id=?", (watch_id,))
        return (json.loads(rows[0]["body"]) if rows and rows[0]["body"] else {}).get("scheduled")


# --------------------------------------------------------------------------- lane 2's delivery

# @beacon[
#   id=engine-sb@return_deliver,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=Lane 2's delivery (contract YTGG90 §6.7): persist the original notice event, rule, key and authored text before registry, held or direct delivery. Recovery uses that same identity and the existing wake, Door and Digest receipt owners. A no-hook child persists Digest.prepare's exact mapping before _wake(prepared=); only Digest.take marks those ids. Refusal alone may use again; unknown is never resent. The exact held row's successor receipt finishes the same authored notice without another wake. Keeper-built boards retain their existing attachment path.,
# ]
def deliver(sb, program: str, text: str, *, watch_id: int | None = None, event=None, rule=None, now=None,
            again: bool = False, fresh: bool = True, owner_row: dict | None = None) -> dict:
    """One lane-2 notice to the program's current Conductor, resolved here by the qualified rule. ``fresh`` (the
    route child's send) re-reads Meta now; the pass's own notices resolve on the engine's latest indexed view — the
    same qualified rule, never a Workflowy read inside the pass. Only delivered/pending receipts return
    ``delivered``; refused or failed/unproved wakes return their exact evidence, never optimistic success.
    A no-hook child's ``owner_row`` retains the exact prepared Digest mapping with the original wake key.
    Keeper-built boards omit that prepared path. The original notice identity and text are durable before any
    registry lookup or hold, so a matched-rule wake never recovers under a generic boundary's rule or text."""
    notice = _record_notice(sb, owner_row, watch_id, text, event=event, rule=rule)
    event, rule, text = notice["event"], notice["rule"], notice["text"]
    held = _held_notice(sb, owner_row, program, event=event, rule=rule)
    if held and held.get("taken_key"):
        return {"delivered": f"conductor:{program}",
                "digest_receipt": {"digest_id": held["id"], "key": held["taken_key"],
                                   "basis": "Digest's delivered or pending receipt; native session not re-derived"}}
    try:
        view = sb.meta.program(program, fresh=fresh)
    except Exception as error:  # noqa: BLE001 — the registry itself unread: UNKNOWN, never a death
        return _hold(sb, watch_id, "unknown", f"its registry could not be read ({type(error).__name__})",
                     now=now, owner_row=owner_row)
    reading = acting_conductor(view)
    current, why = reading
    if current:
        prepared = _prepare_notice(sb, owner_row, watch_id, current["session"], program, text,
                                   event=event, rule=rule) if fresh else None
        got = sb._wake(f"conductor:{program}", text, event=event, rule=rule, program=program, now=now,
                       session=current["session"], again=again, **({"prepared": prepared} if prepared else {}))
        if got is not None:
            state = (got.get("receipt") or {}).get("state")
            if state in ("delivered", "pending"):
                return {"delivered": current["session"], "wake": got, "number": current.get("number")}
            if state == "refused":
                return {"refused": current["session"], "wake": got, "why": f"its wake is {state}"}
        rows = sb.store.read("SELECT * FROM sb_actions WHERE kind='wake' AND event IS ? AND rule=?",
                             (event, rule))
        saved = return_actions._view(rows[0]) if rows else {}
        state = saved.get("state")
        receipt = saved.get("receipt") or {}
        if state == "refused":
            return {"refused": current["session"], "wake": saved,
                    "why": "its wake was refused before; nothing was sent yet"}
        if receipt.get("state") in ("delivered", "pending"):
            return {"delivered": receipt.get("session") or current["session"], "wake": saved,
                    "number": current.get("number")}
        return {"held": "unknown", "wake": got or saved,
                "why": f"its wake is {state or 'unproved'} with no accepted receipt: "
                       f"{json.dumps((got or saved).get('evidence') or {})}"}
    if reading.status == ConductorStatus.UNKNOWN:
        return _hold(sb, watch_id, "unknown", why, now=now, owner_row=owner_row)
    if owner_row is None:
        digest.add(sb.store, program, text, held=True, now=now)
    elif held is None:
        # Digest.add and the local owner's exact row-id link share the existing short sb transaction.
        # No native or Workflowy read runs here, and neither formatting nor taken semantics has a second writer.
        with sb.store.write("sb"):
            fresh = return_actions._row(sb.store, owner_row["id"], by_id=True) or owner_row
            held_notices = dict((fresh.get("evidence") or {}).get("held_notices") or {})
            key = actions.key_of("wake", event, rule=rule)
            if key not in held_notices:
                held_notices[key] = digest.add(sb.store, program, text, held=True, now=now)
                _update_evidence(sb.store, owner_row, held_notices=held_notices)
    return {"held": "nobody", "why": why}


def _held_notice(sb, row, program, *, event, rule):
    """The exact held row this notice queued, including a later receipt by the existing Digest owner."""
    if row is None:
        return None
    fresh = return_actions._row(sb.store, row["id"], by_id=True) or row
    original = (fresh.get("evidence") or {}).get("return_notice") or {}
    event, rule = original.get("event", event), original.get("rule", rule)
    key = actions.key_of("wake", event, rule=rule)
    rid = ((fresh.get("evidence") or {}).get("held_notices") or {}).get(key)
    if rid is None:
        return None
    rows = sb.store.read("SELECT * FROM sb_digest WHERE id=?", (rid,))
    return dict(rows[0]) if rows else None


def _hold(sb, watch_id: int | None, kind: str, why: str, *, now=None, owner_row=None) -> dict:
    """Patch only the hold on committed custody, never replay a stale episode over its owner."""
    if watch_id is not None:
        with sb.store.write("sb"):
            rows = sb.store.read("SELECT * FROM sb_watches WHERE id=?", (watch_id,))
            row = watches.view(rows[0]) if rows else None
            if row is not None and row.get("state") != "closed":
                if owner_row is not None:
                    row = _route_watch(sb.store, row, owner_row)
                _save_episode(sb.store, watch_id,
                              {"route_action": (row.get("episode") or {}).get("route_action"),
                               "hold": {"kind": kind, "why": why, "at": now}})
    return {"held": kind, "why": why}


def _update_evidence(store: Store, row: dict, **fields) -> dict:
    """Merge this child's custody evidence without losing its process claim or prepared notice."""
    with store.write("sb") as tx:
        current = tx.execute("SELECT evidence FROM sb_actions WHERE id=?", (row["id"],)).fetchone()
        evidence = json.loads(current["evidence"]) if current and current["evidence"] else {}
        evidence.update(fields)
        tx.execute("UPDATE sb_actions SET evidence=? WHERE id=?", (json.dumps(evidence, sort_keys=True), row["id"]))
    return evidence


# --------------------------------------------------------------------------- the return projection (§6.12)

def _observation_record(w: dict, episode: dict, *, handler: str) -> dict | None:
    """The projection record of one established episode (contract §6.12): U1's own id and clock exactly as its
    evidence owner gave them, the kind from the target, the handler always explicit. A record without the owner's
    id or clock is never published — and never published without its handler either (U1's validator would default
    the handler and claim one nobody chose); the episode keeps a named gap instead."""
    return_id = (episode or {}).get("return_id")
    returned_at = (episode or {}).get("owner_returned_at")
    if not return_id or not returned_at:
        return None
    target = w.get("return_target") or {}
    record = {"program": w.get("program"), "return_id": return_id, "returned_at": returned_at,
              "kind": "relay" if target.get("kind") == "relay" else "seat", "handler": handler}
    if record["kind"] == "relay":
        record["series"] = target.get("series") or (episode or {}).get("series")
    else:
        record["target_session"] = target.get("session") or w.get("target")
    return record


def _observe_patch(w: dict, episode: dict, handler: str, *, handled_at=None, updates=None, now=None) -> dict:
    """The durable observation value for one established episode, as its episode's custody merge rides it
    (contract §6.12): U1's own pending shape — the exact record stored unpublished in the same write as the
    transition it describes, publication the next step through ``publish_observations``. ``handled_at`` (an epoch)
    and ``updates`` (a real receipt's native identity) merge onto the value already stored; a record the episode
    cannot name keeps its gap."""
    now = time.time() if now is None else now
    existing = (episode or {}).get("observation") or {}
    record = _observation_record(w, episode, handler=handler)
    if record is None:
        return {"observation": {"gap": existing.get("gap")
                                or "its owner's return id or clock was not kept beside the episode"}}
    import conductor_bookkeeping as bookkeeping
    value = {**(existing.get("value") or {}), **record}
    if updates:
        value.update(updates)
    if handled_at is not None:
        value["handled_at"] = bookkeeping._utc(handled_at)
    return {"observation": {"value": value, "published": False, "error": None, "stored_at": now}}


def _observe_receipt(store: Store, w: dict, episode: dict, *, wake: dict | None = None,
                     receipt: dict | None = None, digest_receipt: dict | None = None, now=None) -> None:
    """A delivered lane-2 receipt finishes the episode's record (contract §6.12): the Door's actual native identity
    — the receipt's session and its message id, never an action id or a once key — and handled_at at that receipt;
    a held row's successor Digest receipt contributes only the taken row's clock (a digest key is never an input
    id). A refused or unknown wake merges nothing."""
    wake = wake or {}
    got = receipt or wake.get("receipt") or {}
    handled_at = wake.get("done_at")
    updates = {}
    if digest_receipt:
        rows = store.read("SELECT taken_at FROM sb_digest WHERE id=?", (digest_receipt.get("digest_id"),))
        handled_at = (rows[0]["taken_at"] if rows and rows[0]["taken_at"] is not None else None) or handled_at
    elif got.get("session") and got.get("message_id"):
        updates = {"base_session": got["session"], "input_id": got["message_id"]}
        handled_at = handled_at or now
    _save_episode(store, w["id"], {"route_action": episode.get("route_action"),
                                   **_observe_patch(w, episode, "Conductor", handled_at=handled_at or now,
                                                    updates=updates, now=now)})
    publish_observations(store, w.get("program"))


# @beacon[
#   id=engine-sb@return_publish_observations,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=The one observation-repair entry (contract YTGG90 §6.12): publish every stored unpublished projection value of one program, oldest first, through U1's unchanged observe_return into the program's existing returns.jsonl, reading its return watches closed rows included the way U1's _flush_observations retries its pending records. A failed append keeps the exact pending value with its error for the next child; nothing gates on it, nothing else retries, and the keeper's pass never calls this.,
# ]
def publish_observations(store: Store, program: str | None = None) -> list[str]:
    """Publish every stored, unpublished observation value of one program, oldest first (contract §6.12), through
    U1's unchanged ``observe_return``; the one repair entry, called by ``return_actions.run`` after its claim and
    by the child paths that finish a record. A program with no ``[ap:…]`` core keeps its named gap."""
    import conductor_bookkeeping as bookkeeping
    said = []
    for r in store.read("SELECT * FROM sb_watches WHERE rule=?", (RETURN_WATCH_RULE,)):
        w = watches.view(r)
        if program is not None and _core(w.get("program")) != _core(program):
            continue
        path = observation_file_for(w.get("program"))
        pending = [(episode, episode.get("observation") or {})
                   for episode in _episode_records(w).values()
                   if isinstance((episode.get("observation") or {}).get("value"), dict)
                   and (episode.get("observation") or {}).get("published") is False]
        pending.sort(key=lambda pair: (pair[1].get("stored_at") or 0, pair[0].get("route_action") or 0))
        for episode, obs in pending:
            if path is None:
                _save_episode(store, w["id"], {"route_action": episode.get("route_action"),
                                               "observation": {**obs, "published": False,
                                                               "error": "the program names no [ap:…] core; "
                                                                        "its projection path is unknown"}})
                continue
            try:
                bookkeeping.observe_return(obs["value"], observation_file=path)
                _save_episode(store, w["id"], {"route_action": episode.get("route_action"),
                                               "observation": {**obs, "published": True, "error": None}})
                said.append(f"{w.get('program')}: return {obs['value'].get('return_id')} published")
            except Exception as error:  # noqa: BLE001 — the exact pending value survives, and work goes on
                _save_episode(store, w["id"], {"route_action": episode.get("route_action"),
                                               "observation": {**obs, "published": False,
                                                               "error": f"{type(error).__name__}: {error}"}})
    return said


def _start_observation_outcome(store: Store, c: dict, *, proved: bool, now=None) -> None:
    """A fired COMMITMENT start's outcome reaches the episode awaiting it (contract §6.12): found by its
    commitment id across the program's return watches, closed rows included — proved, it gains handled_at and
    publishes; a definite failure stays right-censored with its named gap (its Conductor notice is not joined)."""
    now = time.time() if now is None else now
    touched = False
    for r in store.read("SELECT * FROM sb_watches WHERE rule=?", (RETURN_WATCH_RULE,)):
        w = watches.view(r)
        if _core(w.get("program")) != _core(c.get("program")):
            continue
        for episode in _episode_records(w).values():
            if (episode.get("awaits") or {}).get("commitment") != c["id"]:
                continue
            obs = episode.get("observation") or {}
            if proved:
                import conductor_bookkeeping as bookkeeping
                value = dict(obs.get("value") or {})
                value["handled_at"] = bookkeeping._utc(now)
                obs = {**obs, "value": value, "published": False, "error": None}
            else:
                obs = {**obs, "gap": "start failed; its Conductor notice is not joined"}
            _save_episode(store, w["id"], {"route_action": episode.get("route_action"), "observation": obs})
            touched = True
    if touched:
        publish_observations(store, c.get("program"))


def _page_observation_done(store: Store, row: dict, *, now=None) -> None:
    """A PAGE whose every job is proved finishes the episode awaiting it (contract §6.12): found by the
    ``run_page`` action id its route child recorded — handled_at at this close, then published. A scheduled page
    has no awaiting episode and stores nothing."""
    now = time.time() if now is None else now
    program = row.get("program")
    touched = False
    for r in store.read("SELECT * FROM sb_watches WHERE rule=?", (RETURN_WATCH_RULE,)):
        w = watches.view(r)
        if _core(w.get("program")) != _core(program):
            continue
        for episode in _episode_records(w).values():
            if (episode.get("awaits") or {}).get("action") != row["id"]:
                continue
            obs = episode.get("observation") or {}
            value = dict(obs.get("value") or {})
            import conductor_bookkeeping as bookkeeping
            value["handled_at"] = bookkeeping._utc(now)
            _save_episode(store, w["id"], {"route_action": episode.get("route_action"),
                                           "observation": {**obs, "value": value, "published": False,
                                                           "error": None}})
            touched = True
    if touched:
        publish_observations(store, program)


# @beacon[
#   id=engine-sb@return_record_notice,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=Persist one return's authored notice identity before either held or direct delivery (contract YTGG90 §6.7): its original event, wake rule, key and exact text stay on the owning action and episode. Same-key recovery reuses the record. Optional preparation comes only from Digest.prepare outside this short Store transaction; Digest and Door remain the sole format, taken and native receipt owners.,
# ]
def _record_notice(sb, owner_row, watch_id, text, *, event, rule, prepared=None):
    """Retain the original notice, including when there is nobody to receive it yet."""
    notice = {"key": actions.key_of("wake", event, rule=rule), "event": event, "rule": rule, "text": text}
    if owner_row is None:
        return notice
    with sb.store.write("sb"):
        fresh = return_actions._row(sb.store, owner_row["id"], by_id=True) or owner_row
        evidence = fresh.get("evidence") or {}
        notices = dict(evidence.get("notices") or {})
        original = evidence.get("return_notice") if fresh.get("kind") == "route_return" else None
        notice = original or notices.get(notice["key"]) or notice
        if prepared is not None and "prepared" not in notice:
            notice = {**notice, "prepared": prepared}
        notices[notice["key"]] = notice
        fields = {"notices": notices}
        if fresh.get("kind") == "route_return":
            fields["return_notice"] = notice
        _update_evidence(sb.store, owner_row, **fields)
        if watch_id is not None:
            _save_episode(sb.store, watch_id, {"route_action": owner_row["id"], "notice": notice})
        return notice


def _prepare_notice(sb, owner_row, watch_id, session, program, text, *, event, rule):
    """Prepare outside the custody transaction, then persist and reuse exactly the Digest owner's mapping."""
    if owner_row is None and watch_id is not None:
        rows = sb.store.read("SELECT * FROM sb_watches WHERE id=?", (watch_id,))
        w = watches.view(rows[0]) if rows else {}
        rid = (w.get("episode") or {}).get("route_action")
        owner_row = return_actions._row(sb.store, rid, by_id=True) if rid else None
    if owner_row is None:
        return None
    notice = _record_notice(sb, owner_row, watch_id, text, event=event, rule=rule)
    if getattr(sb.seats.door, "attach", None) is not None:
        return None                              # the Keeper's own attachment remains the engine owner's path
    if "prepared" not in notice:
        prepared = sb.digest.prepare(session, notice["text"], program=program)
        notice = _record_notice(sb, owner_row, watch_id, notice["text"],
                                event=notice["event"], rule=notice["rule"], prepared=prepared)
    return notice["prepared"]


def _route_notice(store: Store, row: dict, episode: dict) -> dict:
    """Read this route's original notice, never reconstruct a matched wake from the no-rule boundary."""
    fresh = return_actions._row(store, row["id"], by_id=True) or row
    return (fresh.get("evidence") or {}).get("return_notice") or episode.get("notice") or {}


def _pending(store: Store, row: dict, evidence: dict, *, owner: str = "child") -> str:
    """Keep the original once intent outcome-free, with its existing owner and exact next action."""
    merged = _update_evidence(store, row, **evidence, continuation={"owner": owner})
    with store.write("sb") as tx:
        tx.execute("UPDATE sb_actions SET state='intended', done_at=NULL, receipt=? WHERE id=?",
                   (json.dumps(evidence, sort_keys=True), row["id"]))
    return f"{row.get('kind')} {row['id']}: pending under {owner}: {merged.get('why') or 'its identity is retained'}"


def _retain_delivery(store: Store, row: dict, w: dict, episode: dict, delivery: dict, *, now=None) -> str:
    """An unaccepted notice keeps this same route child; only its original wake may be reconciled or reopened."""
    why = delivery.get("why") or f"its notice is {delivery.get('held') or delivery.get('refused') or 'unproved'}"
    _save_episode(store, w["id"], {"route_action": episode.get("route_action"), "state": "waking",
                                   "delivery": delivery, "hold": {"kind": "delivery", "why": why, "at": now}})
    return _pending(store, row, {"delivery": delivery, "why": why})


def _finish_delivery(store: Store, w: dict, episode: dict, *, now=None, state="handled", handled_at=None):
    """Finish this route and decide closure atomically with concurrent arms and candidates; a watch holding a
    waiting scheduled item stays open (contract §6.8) — fired and failed items never hold a watch open."""
    with store.write("sb"):
        patch = {"route_action": episode.get("route_action"), "state": state, "hold": None}
        if handled_at is not None:
            patch["handled_at"] = handled_at
        _save_episode(store, w["id"], patch)
        current = watches.view(store.read("SELECT * FROM sb_watches WHERE id=?", (w["id"],))[0])
        episodes = list(_episode_records(current).values())
        consumed = {key for old in episodes for key in old.get("arm_keys", [])}
        if "arm_keys" not in episode:
            consumed.update(w.get("return_arms") or {})
        outstanding = any(old.get("state") in ("claimed", "routing", "waking", "owned") for old in episodes)
        if not outstanding and not current.get("pending_episode") \
                and not (set(current.get("return_arms") or {}) - consumed) \
                and not any(item.get("state") == "waiting"
                            for item in (current.get("scheduled") or {}).values()):
            watches.close_row(store, w["id"], now=now)


# --------------------------------------------------------------------------- the routing child

# @beacon[
#   id=engine-sb@return_snapshot,
#   slice_labels=opc-seat-lifecycle,
#   kind=ast,
#   comment=Switchboard return-lane evidence gatherer calling seat_turn.turn_end directly (via module _turn_end): preserves waiting and gone alongside ended/owner/delivery_attention and dispatches completion identity across all three backends (claude, antigravity, opencode) via rules.backend_of.,
# ]
def _snapshot(sb, w: dict, *, now: float) -> dict:
    """The awaited episode's fixed evidence, gathered here in the child (contract §6.11): the native turn end of the
    exact awaited input, the current output note, and its gate records — absence stays unavailable, never an empty
    success. The claim's own completion witness rides in ``identity`` (the stable return id is read from U1's
    existing owners against it, never re-derived): Claude's ``record.last_input_uuid`` and ``result.cursor``,
    Antigravity's ``record.last_input_uuid``, ``generation`` and ``last_rpc_cursor``, an OpenCode closing idle
    marker's id with the newest user message before it; a relay retains the SeriesStore terminal series, outcome and
    ended witness already claimed by its observer. The extraction keys stay P2's."""
    session = ((w.get("return_target") or {}).get("session")) or w.get("target")
    turn = _turn_end(str(session)) if session and not str(session).startswith("[ap:") else None
    native = {"phase": "unobserved", "messages": [], "input_id": None}
    identity = None
    if turn is not None:
        ended = {"done": "ended", "attention": "ended", "failed": "ended"}.get(turn.phase, turn.phase or "unknown")
        evidence = getattr(turn, "evidence", None) or {}
        native = {"phase": ended, "raw_phase": turn.phase, "owner": getattr(turn, "owner", None),
                  "delivery_attention": bool(getattr(turn, "delivery_attention", False)),
                  "error": turn.error, "reasons": list(turn.reasons),
                  "messages": _final_messages(turn), "input_id": _input_id(turn)}
        from engine.meta import rules as meta_rules
        backend = meta_rules.backend_of(str(session))
        if backend == "claude":
            record = evidence.get("record") or {}
            identity = {"kind": "seat", "backend": "claude", "input": record.get("last_input_uuid"),
                        "cursor": (evidence.get("result") or {}).get("cursor")}
        elif backend == "antigravity":
            record = evidence.get("record") or {}
            identity = {"kind": "seat", "backend": "antigravity", "input": record.get("last_input_uuid"),
                        "generation": record.get("generation"), "cursor": record.get("last_rpc_cursor")}
        else:
            idle = evidence.get("idle") or {}
            messages = evidence.get("messages") or []
            marker = next((i for i, m in enumerate(messages) if isinstance(m, dict) and m.get("id") == idle.get("id")),
                          len(messages))
            users = [m.get("id") for m in messages[:marker] if isinstance(m, dict) and m.get("type") == "user"]
            identity = {"kind": "seat", "backend": "opencode", "idle": idle.get("id"),
                        "last_user": users[-1] if users else None}
    if (w.get("return_target") or {}).get("kind") == "relay":
        claimed = w.get("episode") or {}
        identity = {key: claimed.get(key) for key in ("series", "outcome", "ended")}
        identity["kind"] = "relay"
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
    text = result.get("text") or record.get("last_message") or record.get("last_words") or ""
    if text:
        out.append(text if isinstance(text, str) else "")
    return [m for m in out if isinstance(m, str) and m.strip()]


def _input_id(turn) -> str | None:
    evidence = getattr(turn, "evidence", None) or {}
    record = evidence.get("record") or {}
    return record.get("last_input_uuid") or evidence.get("input_id")


def _episode_records(w: dict) -> dict:
    """One existing history of route claims, including a legacy pending pointer's record."""
    records = dict(w.get("return_episodes") or {})
    current = w.get("episode") or {}
    if current.get("route_action"):
        records.setdefault(str(current["route_action"]), current)
    pending = w.get("pending_episode") or {}
    if pending.get("route_action"):
        records.setdefault(str(pending["route_action"]),
                           {**pending, "candidate": True, "candidate_of": current.get("route_action")})
    return records


def _save_episode(store: Store, watch_id: int, episode: dict, *, promote: bool = False) -> dict:
    """Merge this route's patch inside the existing sb transaction; never replace another route's history.

    Promotion follows the existing action-id creation order. A late write from an older child can update its own
    record, but cannot move the current pointer backward or clear another child's pending candidate.
    """
    with store.write("sb"):
        w = watches.view(store.read("SELECT * FROM sb_watches WHERE id=?", (watch_id,))[0])
        route_id = episode.get("route_action")
        episodes = _episode_records(w)
        previous = w.get("episode") or {}
        previous_id = previous.get("route_action")
        existing = episodes.get(str(route_id)) or (previous if previous_id == route_id else {})
        episode = {**existing, **episode}
        if promote:
            episode["candidate"] = False
        if route_id:
            episodes[str(route_id)] = episode
        current = not episode.get("candidate") and (
            not previous_id or previous_id == route_id or (promote and route_id and route_id > previous_id))
        fields = {"return_episodes": episodes}
        if current:
            fields["episode"] = episode
            arms = w.get("return_arms") or {}
            target = next((arms[key].get("target") for key in episode.get("arm_keys", []) if key in arms), None)
            if target:
                fields["return_target"] = target
        candidates = [record for record in episodes.values() if record.get("candidate")]
        fields["pending_episode"] = min(candidates, key=lambda record: record["route_action"]) if candidates else None
        return watches.update(store, watch_id, **fields)


def _route_watch(store: Store, w: dict, row: dict) -> dict:
    """Read the episode and authored targets belonging to this route, not a later arm's newest target."""
    rows = store.read("SELECT * FROM sb_watches WHERE id=?", (w["id"],))
    w = watches.view(rows[0]) if rows else w
    episode = _episode_records(w).get(str(row["id"])) or w.get("episode") or {}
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


def _completion_witness(snapshot: dict):
    """A native completion witness is available only when its backend actually named the completion."""
    identity = snapshot.get("identity") or {}
    if identity.get("kind") == "relay":
        return identity if identity.get("series") and identity.get("outcome") and identity.get("ended") else None
    if (snapshot.get("native") or {}).get("phase") != "ended":
        return None
    if identity.get("backend") == "claude":
        return identity if identity.get("input") and identity.get("cursor") else None
    return identity if identity.get("idle") else None


# @beacon[
#   id=engine-sb@return_identity,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=The completion episode's stable return id (contract YTGG90 §6.10): consume U1's unchanged id against the already durable native witness and authored input, keeping the evidence owner's own returned-at clock beside the id for the §6.12 projection; relay evidence uses its terminal basis and U1's normalized ended clock. Replay keeps the original witness, id and clock; newest-turn mismatches remain qualified and cannot support owned.,
# ]
def _establish_return_id(sb, w: dict, episode: dict, snapshot: dict, *, now=None) -> dict:
    """The completion episode's stable return id (contract §6.10; U1 identity rule GPD1Z1 §6.12), read in the child
    from U1's existing owners — ``seat_return_evidence`` / ``relay_return_evidence`` — and persisted once on the
    claimed episode beside the owner's own clock (``owner_returned_at``, the projection's ``returned_at`` — never
    the pass time, never a reassociated newer turn). The claim's own witness (``_snapshot``'s ``identity``, or a
    relay claim's series, outcome and ended clock) must name this exact completion or input generation: U1 reads
    the seat's *newest* turn, so a newer turn is another episode, and its id is never used. → the episode fields to
    persist: ``return_id`` (U1's own value, unchanged) with ``owner_returned_at``, or ``return_id_why`` — a
    qualified absence that can never support ``owned``."""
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
                return {"return_id": claimed["return_id"], "owner_returned_at": claimed["returned_at"]}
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
            return {"return_id": claimed["return_id"], "owner_returned_at": claimed["returned_at"]}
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


# @beacon[
#   id=engine-sb@return_route_action,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=The detached return router (contract YTGG90 §§6.1, 6.10, 6.12): persist the claimed witness and original clock before U1's unchanged identity lookup — keeping the evidence owner's clock beside the id, or a named coverage gap when there is none — compare a newly armed candidate without erasing the prior owner, then run the authored match or current-policy boundary, storing each episode's projection value with its transition and publishing through the one repair entry. Recovery uses the same snapshot, route and notice key; a durable provider owner suppresses U2's default wake.,
# ]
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
    snapshot = episode.get("snapshot")
    candidate = bool(episode.get("candidate"))
    if not snapshot or (candidate and (not _completion_witness(snapshot) or not _awaited_input(w, snapshot))):
        if snapshot:
            episode = {**episode, "unavailable_snapshot": episode.get("unavailable_snapshot") or snapshot}
        snapshot = _snapshot(sb, w, now=now_now)
    episode = {**episode, "snapshot": snapshot}
    if not candidate:
        episode.setdefault("returned_at", now_now)
    patch = {"route_action": episode.get("route_action"), "snapshot": snapshot}
    for field in ("returned_at", "unavailable_snapshot"):
        if field in episode:
            patch[field] = episode[field]
    _save_episode(store, w["id"], patch)               # durable before the owner's later native read
    raw = watches.view(store.read("SELECT * FROM sb_watches WHERE id=?", (w["id"],))[0])
    if candidate:
        previous = _episode_records(raw).get(str(episode.get("candidate_of"))) or raw.get("episode") or {}
        prior = previous.get("snapshot") or {}
        if not _completion_witness(snapshot):
            return _pending(store, row, {"why": "the newly armed completion has no readable native witness yet"})
        same = snapshot.get("identity") == prior.get("identity")
        if same and not _awaited_input(w, snapshot):
            return _pending(store, row, {"why": "the newly armed input has not supplied a different completion yet"})
        if same:
            with store.write("sb"):
                current = watches.view(store.read("SELECT * FROM sb_watches WHERE id=?", (w["id"],))[0])
                previous = _episode_records(current).get(str(episode.get("candidate_of"))) \
                    or current.get("episode") or {}
                _save_episode(store, w["id"], {"route_action": previous.get("route_action"),
                    "arm_keys": list(dict.fromkeys(
                        [*(previous.get("arm_keys") or []), *(episode.get("arm_keys") or [])]))})
                _save_episode(store, w["id"], {"route_action": row["id"], "candidate": False,
                                               "state": "duplicate", "duplicate_of": previous.get("route_action")})
            return _close(store, row, act, "done",
                          {"duplicate": same, "why": "the candidate is not a newly awaited completion"}, now=now)
        episode.setdefault("returned_at", now_now)
        _save_episode(store, w["id"], episode, promote=True)
    identity = _establish_return_id(sb, w, episode, snapshot, now=now_now)
    episode = {**episode, **identity}
    patch = {"route_action": episode.get("route_action"), **identity}
    if identity.get("return_id_why") and not identity.get("return_id"):
        # no U1 id: no record and a named coverage gap kept beside the episode (contract §6.12); never an id minted
        patch["observation"] = {"gap": (episode.get("observation") or {}).get("gap")
                                or identity["return_id_why"]}
    _save_episode(store, w["id"], patch)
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
    _save_episode(store, w["id"], {"route_action": episode.get("route_action"), "snapshot": snapshot})
    w = _route_watch(store, watches.view(store.read("SELECT * FROM sb_watches WHERE id=?", (w["id"],))[0]), row)
    if matched is None:
        said = _boundary(sb, store, row, act, w, episode, snapshot, now=now)
    else:
        label, arm, got = matched
        got = {**got, "matched_ids": ledger}
        said = _matched(sb, store, row, act, w, episode, label, arm, got, now=now)
    publish_observations(store, w.get("program"))
    return said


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
        _save_episode(store, w["id"], {"route_action": episode.get("route_action"),
                                       "state": "rearmed", "handled_at": now})
        _close(store, row, act, "done", {"rule": rule_id, "action": kind}, now=now)
        return f"{label}:{rule_id}: still running; its watch is retained, no paid re-arm"
    if kind == "none":
        _save_episode(store, w["id"], {"route_action": episode.get("route_action"),
                                       **_observe_patch(w, episode, "script", handled_at=now, now=now)})
        _finish_delivery(store, w, episode, now=now, handled_at=now)
        digest.add(store, w.get("program"), line, now=now)
        _close(store, row, act, "done", {"rule": rule_id, "action": kind}, now=now)
        return f"{label}:{rule_id}: recorded and queued, no gate and no new decision"
    if kind == "wake":
        _save_episode(store, w["id"], {"route_action": episode.get("route_action"), "state": "waking",
                                       "handled_at": now,
                                       **_observe_patch(w, episode, "Conductor", now=now)})
        got_delivery = deliver(sb, w.get("program"), line, watch_id=w["id"], event=row.get("event"),
                               rule=f"return:{rule_id}", now=now, owner_row=row)
        if "delivered" not in got_delivery:
            _retain_delivery(store, row, w, episode, got_delivery, now=now)
            why = got_delivery.get("held") or got_delivery.get("refused") or "unknown"
            return f"{label}:{rule_id}: lane 2 held ({why}: {' '.join(str(got_delivery.get('why') or '').split())[:120]})"
        _observe_receipt(store, w, episode, wake=got_delivery.get("wake"),
                         digest_receipt=got_delivery.get("digest_receipt"), now=now)
        _finish_delivery(store, w, episode, now=now)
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
        _save_episode(store, w["id"], {"route_action": episode.get("route_action"), "state": "fired",
                                       "handled_at": now, "rule": rule_id,
                                       "awaits": {"commitment": c["id"]},
                                       **_observe_patch(w, episode, "script", now=now)})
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
    _save_episode(store, w["id"], {"route_action": episode.get("route_action"),
                                   "awaits": {"action": fresh["id"] if fresh else None},
                                   **_observe_patch(w, episode, "script", now=now)})
    _finish_delivery(store, w, episode, now=now, state="fired", handled_at=now)
    digest.add(store, w.get("program"), line, now=now)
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
    if action_id is not None and not isinstance(action_id, (int, float, str, bytes)):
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
        _save_episode(store, w["id"], {"route_action": episode.get("route_action"),
                                       "state": "owned", "owner": {"action": route["action"]},
                                       "boundary": route, "hold": None})
        _close(store, row, act, "done", {"boundary": route}, now=now)
        return f"owned by action {route['action']}: nothing delivered; its owner settles this return"
    text = f"{w.get('target')} returned: {route.get('reason')}."
    _save_episode(store, w["id"], {"route_action": episode.get("route_action"),
                                   "state": "routing", "boundary": route,
                                   **_observe_patch(w, episode, "Conductor", now=now)})
    got_delivery = deliver(sb, program, text, watch_id=w["id"], event=row.get("event"),
                           rule=f"return:{row.get('rule')}", now=now, owner_row=row)
    if "delivered" in got_delivery:
        _observe_receipt(store, w, episode, wake=got_delivery.get("wake"),
                         digest_receipt=got_delivery.get("digest_receipt"), now=now)
        _finish_delivery(store, w, episode, now=now)
        said = f"lane 2 to {got_delivery.get('delivered')} ({route.get('reason')})"
    else:
        _retain_delivery(store, row, w, {**episode, "boundary": route}, got_delivery, now=now)
        return f"lane 2 held ({got_delivery.get('held') or got_delivery.get('refused')}: " \
               f"{' '.join(str(got_delivery.get('why') or '').split())[:120]})"
    _close(store, row, act, "done", {"boundary": route, **got_delivery}, now=now)
    return said


def _context_map(sb, w: dict, episode: dict, snapshot: dict, *, policy) -> dict:
    """The §6.10 ReturnContext, one mapping, ``schema_version: 1`` — its keys are the contract's list: schema
    version, canonical program, owner address and current tenure/session with coverage; stable return id, native
    completion/input generation and returned-at provenance; target and output with the exact fixed fields already
    read; the source U1 operation/page/input digest and its start receipts; the exact stored ``then`` and opaque
    ``on_return``; live-row and previous-job references; a reference to the same engine digest, not a copy; available
    output-size/context observations, each with its basis or unavailable reason; the program's policy mapping as
    data; and ``current``, the return's current outcome fields (``_current_fields``, additive for U3's heavy signal).
    The policy is read at the boundary, never stored."""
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
        "current": _current_fields(snapshot),
    }


def _current_fields(snapshot: dict) -> dict:
    """The return's current outcome fields as data for an installed provider (U3 lock 1AJIEE §6.2's third signal),
    read only from this episode's own snapshot with the established readers: the output note's current landing
    (``oc_landing.read_landing``: PARTIAL, Result, or none after a later Continuation), a relay owner's terminal outcome
    reason, and — under a current Result or PARTIAL — the note's last parsed gate record's ``verdict``, ``findings``
    and an exact ``outcome`` field. No prompt, title or quoted text is searched; an empty mapping means unavailable,
    never a plain outcome."""
    if not isinstance(snapshot, dict):
        return {}
    out: dict = {}
    note = snapshot.get("note")
    landing = None
    if isinstance(note, str) and note.strip():
        from oc_landing import read_landing
        landing = read_landing(note).state
        out["landing"] = landing
        if landing == "partial":
            out["outcome"] = "PARTIAL"
    identity = snapshot.get("identity") if isinstance(snapshot.get("identity"), dict) else {}
    if identity.get("kind") == "relay":
        outcome = identity.get("outcome")
        reason = outcome.get("reason") if isinstance(outcome, dict) else None
        if reason in ("blocked", "contract"):
            out.setdefault("outcome", reason)
    records = snapshot.get("gate_records")
    if landing in ("result", "partial") and isinstance(records, list) and records:
        last = records[-1]
        fields = last.get("fields") if isinstance(last, dict) and not last.get("unparsed") else None
        if isinstance(fields, dict):
            for key in ("verdict", "findings"):
                if key in fields:
                    out[key] = fields[key]
            if fields.get("outcome") in ("blocked", "contract", "PARTIAL"):
                out.setdefault("outcome", fields["outcome"])
    if out:
        out["basis"] = "this episode's snapshot: oc_landing, the relay owner's outcome, the last gate record"
    return out


def _settle_route(sb, store: Store, row: dict, act, w: dict, *, now=None) -> str:
    """A dead routing child's settlement, judged from the row's own receipts (contract §6.11): an episode already
    handled, fired or re-armed stays so; an owned episode is settled by checking the same ownership
    predicate against the store, never a default delivery. A durable provider claim is rediscovered before a
    claimed episode re-routes under fresh policy, retaining its original snapshot, clock and id. A claimed episode
    with no snapshot resumes that original claim rather than waiting for a consumed event to replay. A refused,
    held or interrupted lane-2 send retains this action and settles by the original Door identity; only proved
    refusal reopens the same wake through ``again``."""
    episode = w.get("episode") or {}
    state = episode.get("state")
    if state == "owned":
        holds, why = owned_return(store, (episode.get("owner") or {}).get("action"), w.get("program"),
                                  w["id"], episode.get("return_id"))
        if holds:
            return _close(store, row, act, "done", {"settled": "owned", "owner": episode.get("owner")}, now=now)
        _save_episode(store, w["id"], {"route_action": episode.get("route_action"), "state": None})
        return _close(store, row, act, "done",
                      {"settled": "its owned action no longer holds this return; the episode re-routes", "why": why},
                      now=now)
    if state in ("handled", "fired", "rearmed"):
        return _close(store, row, act, "done", {"settled": state}, now=now)
    owner = _durable_owner(store, w, episode)
    if owner is not None:
        _save_episode(store, w["id"], {"route_action": episode.get("route_action"),
                                       "state": "owned", "owner": {"action": owner["action"]},
                                       "boundary": owner, "hold": None})
        return _close(store, row, act, "done", {"boundary": owner}, now=now)
    if not episode.get("snapshot"):
        return route_action(store, row, act, now=now, settle=False)
    if state in ("routing", "waking"):
        return _settle_route_delivery(sb, store, row, act, w, episode, now=now)
    if state == "claimed":
        # its snapshot is durable but the child died before the boundary: this settlement re-routes it in place,
        # so the episode is never stranded between its claim and its route
        return route_action(store, row, act, now=now, settle=False)
    return route_action(store, row, act, now=now, settle=False)


def _settle_route_delivery(sb, store: Store, row: dict, act, w: dict, episode: dict, *, now=None) -> str:
    """The lane-2 send interrupted (contract §7): settle by the durable Door identity, never a fresh send. The
    route's wake is the engine's ``wake`` action under its event and its ``return:`` rule, and the Door records the
    message's exact id in the once record before it sends — so: an intent holding a message id is reconciled by
    that same id. Delivered or pending takes the exact prepared rows and finishes this episode; unknown keeps
    the native identity. Only proved refusal may reopen through ``again``; an intended row with no Door intent
    resumes its original send, while a failed action with no accepted receipt is never optimistic delivery."""
    now = time.time() if now is None else now
    notice = _route_notice(store, row, episode)
    rule_tag = notice.get("rule") or f"return:{row.get('rule')}"
    event = notice.get("event", row.get("event"))
    rows = store.read("SELECT * FROM sb_actions WHERE kind='wake' AND event IS ? AND rule=?",
                      (event, rule_tag))
    wake = return_actions._view(rows[0]) if rows else None
    if wake is None:
        return _settle_route_send(sb, store, row, act, w, episode, None, now=now)
    with store.once(wake["key"]) as once:
        intent, outcome = once.intent, once.outcome
    if wake["state"] == "refused" and intent is None:
        return _settle_route_send(sb, store, row, act, w, episode, wake, now=now)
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
        attached = _take_attached(sb, row, episode, wake["key"], state)
        _observe_receipt(store, w, episode, wake=wake,
                         receipt={"state": state, "message_id": getattr(receipt, "message_id", None),
                                  "session": getattr(receipt, "session", None)}, now=now)
        _finish_delivery(store, w, episode, now=now)
        return _close(store, row, act, "done",
                      {"settled": f"its notice is out under {(intent or {}).get('message_id')}", "receipt": state,
                       "digest": attached, "wake_key": wake["key"], "message_id": receipt.message_id,
                       "session": receipt.session},
                      now=now)
    return _retain_delivery(store, row, w, episode,
                            {"held": "unknown", "receipt": state, "wake": wake,
                             "why": f"its wake is {state or 'unknown'}; the original message id is kept, never resent"},
                            now=now)


def _settle_route_send(sb, store: Store, row: dict, act, w: dict, episode: dict, wake: dict | None, *,
                       now=None) -> str:
    """Resume an unsent intended wake, or reopen a proved refusal through the existing same-key path.

    Unreadable/no-current registry answers retain this child. Failed/unproved actions are not resent; an exact
    held-line receipt from the Digest owner can finish the notice without buying a second native input.
    """
    now = time.time() if now is None else now
    route = episode.get("boundary") or {}
    notice = _route_notice(store, row, episode)
    text = notice.get("text") or f"{w.get('target')} returned: {route.get('reason')}."
    event = notice.get("event", row.get("event"))
    rule = notice.get("rule") or f"return:{row.get('rule')}"
    program = w.get("program")
    state, delivered, got_delivery = None, False, None
    if wake is not None and wake["state"] == "intended":
        try:
            view = sb.meta.program(program, fresh=True)
        except Exception as error:  # noqa: BLE001 — the registry itself unread: UNKNOWN, never a death
            return _retain_delivery(store, row, w, episode,
                                    {"held": "unknown", "why": f"its registry could not be read "
                                                               f"({type(error).__name__})"}, now=now)
        current, why = acting_conductor(view)
        if not current:
            return _retain_delivery(store, row, w, episode, {"held": "unknown", "why": why}, now=now)
        prepared = _prepare_notice(sb, row, w["id"], current["session"], program, text,
                                   event=event, rule=rule)
        if prepared is None:
            message, taken = sb.digest.attach(current["session"], text, program=program)
        else:
            message = prepared["message"]
            taken = lambda state, key: sb.digest.take(prepared["digest_ids"], state, key)
        from . import LABEL
        got = actions.wake(store, sb.seats.door, wake, current["session"], message, label=LABEL, now=now)
        state = (got.get("receipt") or {}).get("state")
        taken(state, wake["key"])
    else:
        if wake is not None and wake["state"] not in ("refused", "intended"):
            return _retain_delivery(store, row, w, episode,
                                    {"held": "unknown", "wake": wake,
                                     "why": f"its wake is {wake['state']} with no accepted receipt; nothing resent"},
                                    now=now)
        got_delivery = deliver(sb, program, text, watch_id=w["id"], event=event, rule=rule,
                               now=now, again=bool(wake and wake["state"] == "refused"), owner_row=row)
        if "delivered" in got_delivery:
            state, delivered = ((got_delivery.get("wake") or {}).get("receipt") or {}).get("state"), True
        else:
            return _retain_delivery(store, row, w, episode, got_delivery, now=now)
    if delivered or state in ("delivered", "pending"):
        _observe_receipt(store, w, episode, wake=(got_delivery or {}).get("wake"),
                         digest_receipt=(got_delivery or {}).get("digest_receipt"), now=now)
        _finish_delivery(store, w, episode, now=now)
        if (got_delivery or {}).get("digest_receipt"):
            return _close(store, row, act, "done",
                          {"settled": "the successor's existing message delivered its held notice",
                           "digest_receipt": got_delivery["digest_receipt"]}, now=now)
        return _close(store, row, act, "done",
                      {"settled": "its notice was delivered once, later, under the same key", "receipt": state},
                      now=now)
    return _retain_delivery(store, row, w, episode,
                            {"held": "unknown", "receipt": state,
                             "why": f"its wake is {state}; the digest stays queued"}, now=now)


def _take_attached(sb, row: dict, episode: dict, key: str, state: str) -> dict:
    """Only Digest.take writes taken state, using the exact persisted mapping bound to this wake key."""
    fresh = return_actions._row(sb.store, row["id"], by_id=True) or row
    notice = ((fresh.get("evidence") or {}).get("notices") or {}).get(key) or episode.get("notice") or {}
    if notice.get("key") != key or "prepared" not in notice:
        return {"taken": 0, "why": "no exact prepared mapping was persisted for this wake; nothing taken"}
    return {"taken": sb.digest.take(notice["prepared"]["digest_ids"], state, key),
            "digest_ids": notice["prepared"]["digest_ids"]}


def _close(store: Store, row: dict, act, state: str, evidence: dict, *, now=None) -> str:
    """Finish this child and its once key together, retaining its original claim, process and notice evidence."""
    now = time.time() if now is None else now
    prior = (return_actions._row(store, row["id"], by_id=True) or row).get("evidence") or {}
    prior = {key: value for key, value in prior.items() if key != "continuation"}
    if act.outcome is None:
        act.done(state, evidence)
    actions.finish(store, row, state, receipt=evidence,
                   evidence={**prior, **evidence}, now=now)
    return f"{row.get('kind')} {row.get('id')}: {state}"


# @beacon[
#   id=engine-sb@return_start_action,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=U2's armed-start child (contract YTGG90 §6.11): actions.start_seat remains the only starter. Recovery classifies the recorded quick input through finish_first_input; accepted classes adopt, read errors retain the exact identity under this child, and uncertain/withheld retains one attention notice until delivered, then waits on the Conductor without polling or adoption. No read error proves an earlier send absent; no replacement session or input is minted. A proved done finishes the §6.12 episode awaiting this commitment; a definite failure leaves it right-censored with its named gap.,
# ]
def start_action(store: Store, row: dict, act, *, now=None, settle: bool = False, runner=None,
                 sessions_on=None) -> str:
    """Run the one commitment starter, or retain its original pending effect under this child's settlement."""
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
        return _pending(store, row, {"start": got["key"], "outcome": "unknown"})
    _start_observation_outcome(store, c, proved=state == "done", now=now)
    return _close(store, row, act, state, {"start": got["key"], **(got.get("evidence") or {})}, now=now)


def _settle_start(store: Store, row: dict, act, c: dict, *, sessions_on=None, now=None, why: str = "") -> str:
    """A dead start child's settlement, through the one starter's own reconciliation (contract §6.11; the native
    first-input owner IJ0E1A): a session on its socket is adopted; none is recorded failed, never started again; a
    socket that cannot be listed whole stays pending for the next pass. For a recorded fresh quick start (a COMMITMENT whose command is ``seat.quick``) the
    known session's first input is finished first through ``oc_seat.finish_first_input`` — the one native entry
    ([ap:IJ0E1A]), in this settle child only: ``sent`` True or a delivered · pending · acknowledged · accepted
    receipt adopts; ``uncertain`` or ``withheld`` is attention, the Conductor told once with the receipt, never an
    adoption. Read errors prove no accepted input through that read, not absence of an earlier send; they keep
    this same child resumable. An attention classification is never polled again: its one notice is retained
    until accepted, then judgment waits with the Conductor. Other start kinds keep their existing qualification."""
    start = actions.start_of(store, c["id"])
    if start is not None and start["state"] not in ("intended", "would"):
        _start_observation_outcome(store, c, proved=start["state"] == "done", now=now)
        return _close(store, row, act, "done", {"start": start["key"], **(start.get("evidence") or {})}, now=now)
    key = start["key"] if start is not None else f"sb:start_seat:-:{c['id']}"
    saved = (return_actions._row(store, row["id"], by_id=True) or row).get("evidence") or {}
    attention = saved.get("first_input") or {}
    if attention.get("attention"):
        return _start_attention(store, row, c, key, attention, now=now)
    command = c.get("command") or []
    sessions_on = sessions_on or (lambda socket: actions._sessions_on(socket, proof=True))
    sessions = None
    if sessions_on is not None:
        try:
            sessions = sessions_on(f"[ap:{c['socket']}]")
        except Exception as error:  # noqa: BLE001 — an unreadable socket proves nothing: the intent waits
            return _pending(store, row, {"start": key, "outcome": "pending",
                                        "why": f"{type(error).__name__}: {error}"})
    first = None
    if sessions and (command or [""])[0] == "quick":
        known = sessions[0]
        first = _classify_first_input(store, c, known, now=now)
        if first is not None and first.get("nothing_sent"):
            return _pending(store, row,
                            {"start": key, "outcome": "pending", "identity": known, "first_input": first,
                             "why": "the read proved no accepted first input; the original identity stays pending"})
    if first is not None and first.get("attention"):
        _update_evidence(store, row, start=key, outcome="pending", identity=first.get("session"), first_input=first)
        return _start_attention(store, row, c, key, first, now=now)
    if sessions and first is None:
        first = {"qualified": "its first-input acceptance is unproved (no finished first-input classification)"}
    try:
        said = actions.settle_start(store, key, sessions_on=sessions_on, now=now)
    except Exception as error:  # noqa: BLE001 — an unreadable socket proves nothing: the intent waits
        return _pending(store, row, {"start": key, "outcome": "pending",
                                    "why": f"{type(error).__name__}: {error}"})
    state = "done" if "done" in said else "failed"
    _start_observation_outcome(store, c, proved=state == "done", now=now)
    evidence = {"start": key, "settled": said, **({"first_input": first} if first else {}),
                **({"why": why} if why else {})}
    return _close(store, row, act, state, evidence, now=now)


def _start_attention(store: Store, row: dict, c: dict, key: str, first: dict, *, now=None) -> str:
    """Deliver the retained attention classification once, then stop automatic reads and wait on judgment."""
    sb = _child_board(store)
    text = (f"the started session {first.get('session')} on [ap:{c['socket']}] is not adopted: "
            f"its recorded first input is unproved ({first.get('state')}); "
            f"receipt: {json.dumps(first.get('receipt') or {}, sort_keys=True)}. "
            "Nothing was resent and nothing was replaced.")
    got = _resume_notice(sb, store, row, c["program"], text, event=None, rule=f"return:{c['label']}", now=now)
    return _pending(store, row, {"start": key, "outcome": "pending", "identity": first.get("session"),
                                "first_input": first, "notice": got},
                    owner="conductor" if "delivered" in got else "child")


# @beacon[
#   id=engine-sb@return_resume_notice,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=Start and PAGE escalation custody (contract YTGG90 §7): reconcile the existing Door receipt under its original key, take exactly the persisted Digest snapshot on delivered or pending, and reopen only a proved refusal through the existing again path. An unknown message is never resent; an undelivered notice stays with its original child.,
# ]
def _resume_notice(sb, store: Store, row: dict, program: str, text: str, *, event, rule, now=None) -> dict:
    """One start/PAGE escalation through the existing wake: reconcile unknown, reopen only a proved refusal."""
    key = actions.key_of("wake", event, rule=rule)
    wakes = store.read("SELECT * FROM sb_actions WHERE key=?", (key,))
    wake = return_actions._view(wakes[0]) if wakes else None
    if wake is not None:
        receipt = sb.seats.door.receipt(key)
        if receipt is not None:
            if receipt.state in ("delivered", "pending"):
                _take_attached(sb, row, {}, key, receipt.state)
                return {"delivered": receipt.session, "wake": wake,
                        "receipt": {"state": receipt.state, "message_id": receipt.message_id, "key": key}}
            return {"held": "unknown", "wake": wake,
                    "why": f"its original wake is {receipt.state}; its native identity is kept"}
        if wake["state"] not in ("refused", "intended"):
            return {"held": "unknown", "wake": wake, "why": "its wake has no accepted receipt; nothing resent"}
        if wake["state"] == "intended":
            try:
                view = sb.meta.program(program, fresh=True)
                current, why = acting_conductor(view)
            except Exception as error:
                return {"held": "unknown", "why": f"its registry could not be read ({type(error).__name__})"}
            if not current:
                return {"held": "unknown", "why": why}
            prepared = _prepare_notice(sb, row, None, current["session"], program, text, event=event, rule=rule)
            if prepared is None:
                message, taken = sb.digest.attach(current["session"], text, program=program)
            else:
                message = prepared["message"]
                taken = lambda state, key: sb.digest.take(prepared["digest_ids"], state, key)
            from . import LABEL
            got = actions.wake(store, sb.seats.door, wake, current["session"], message, label=LABEL, now=now)
            state = (got.get("receipt") or {}).get("state")
            taken(state, key)
            return {"delivered": current["session"], "wake": got} if state in ("delivered", "pending") else {
                "held": "unknown", "wake": got, "why": f"its wake is {state or got.get('state')}"}
    return deliver(sb, program, text, event=event, rule=rule, now=now, fresh=True, owner_row=row,
                   again=bool(wake and wake["state"] == "refused"))


def _classify_first_input(store: Store, c: dict, known: str, *, now=None) -> dict | None:
    """The recorded fresh quick start's first input, finished or classified through the one native entry
    (``oc_seat.finish_first_input``), here in the settle child only → its exact classification, or None when this
    start has no first-input record to finish (any other start keeps its acceptance qualified)."""
    import oc_seat
    try:
        if not oc_seat.first_input_path(known).is_file():
            return {"qualified": f"no first-input record for {known}: its acceptance is unproved"}
    except Exception:  # noqa: BLE001 — a read error proves no acceptance, not absence of an earlier send
        return {"nothing_sent": "its first-input record could not be read; no accepted input is proved",
                "session": known}
    try:
        got = oc_seat.finish_first_input(known, out=lambda *_: None)
    except (SystemExit, Exception) as error:  # noqa: BLE001 — legacy flag: this read proves no accepted input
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
#   comment=U2's PAGE child (contract YTGG90 §§6.3, 6.8, 6.11): invoke or resume the same U1 operation through execute_step, never its start separately — a matched page:OP row and a scheduled clock:KEY row (its stored plan rides its process evidence) alike. Keep each job's P9 identity and the operation, identity, journal and receipt link. Exceptions retain this owner. Unproved jobs have no once outcome; settlement resumes U1 once, then a still-unproved receipt is escalated once and waits on the Conductor without respawning. Running with a native id finishes; a supplied failed receipt is consumed without inventing native-refusal proof. A clock row whose stored plan names no page or operation sends one exact notice instead of a silent close.,
# ]
def page_action(store: Store, row: dict, act, *, now=None, settle: bool = False, run_operation=None) -> str:
    """Resume one exact U1 operation and preserve every per-job receipt and known waiter.

    Neither an exception nor an unknown job writes a successful once outcome. A later settlement re-enters
    execute_step's journal; if that owner still cannot prove a start, deliver one exact escalation and wait on
    judgment, without polling, replacing the target, or respawning a delivered escalation on every pass. A
    scheduled row (``rule = clock:KEY``) runs its stored plan from its process evidence; its per-job rows carry
    the row's own tag.
    """
    tag = str(row.get("rule") or "")
    program = row.get("program")
    evidence = row.get("evidence") or {}
    attention = evidence.get("page_attention")
    if attention:
        return _page_attention_notice(store, row, attention, program=program, now=now)
    process = evidence.get("process") or {}
    if tag.startswith("clock:"):
        # a scheduled PAGE row: its stored plan rides its process evidence (contract §6.8). A row whose evidence
        # names no page or operation ran nothing: one exact notice, and its once outcome is proved (nothing ran).
        if not process.get("page") or not process.get("operation"):
            return _scheduled_page_missing_plan(store, row, act, program, tag[len("clock:"):], tag, now=now)
        operation = process.get("operation")
        page = process.get("page")
    else:
        operation = tag[len("page:"):] if tag.startswith("page:") else None
        page = process.get("page") or evidence.get("page")
    arms, labels = _page_arms(store, program, operation)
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
    for job, socket in sorted(job_sockets.items()):
        start = actions.intend(store, "start_seat", event=None, rule=f"{tag}:{job}", program=program,
                               target=str(socket), now=now)
        if start is not None:
            return_actions.intend_once(store, start)
    started = _started_rows(store, tag)
    _update_evidence(store, row, operation=operation, page=page, jobs=started, labels=labels)
    try:
        receipt = (run_operation(page, {"commitment_labels": labels, "jobs": started}) if run_operation is not None
                   else _invoke_operation(store, page, labels))
    except Exception as error:  # noqa: BLE001 — only this exact U1 operation may resume its existing journal
        return _pending(store, row, {"operation": operation, "page": page, "jobs": started,
                                    "why": f"{type(error).__name__}: {error}"[:300]})
    _finish_page_jobs(store, row, act, started, receipt, program=program, now=now)
    reference = _receipt_line(receipt)
    result = {"operation": operation, "page": page, "jobs": started, "labels": labels, "operation_receipt": reference}
    jobs = [return_actions._row(store, job["start"]) for job in started]
    pending = [job for job in jobs if job and job["state"] == "intended"]
    notices = [job for job in jobs if job and job["state"] == "failed"
               and "delivered" not in ((job.get("evidence") or {}).get("notice") or {})]
    operation_unknown = reference.get("outcome") in (None, "unknown", "unproved") or (
        reference.get("outcome") == "failed" and not any(job and job["state"] == "failed" for job in jobs))
    if pending or notices or operation_unknown:
        if settle and (pending or operation_unknown):
            identities = [{"key": job["key"], "state": job["state"],
                           "receipt": (job.get("evidence") or {}).get("receipt") or {
                               "status": (job.get("evidence") or {}).get("status"),
                               "target": (job.get("evidence") or {}).get("target")}}
                          for job in jobs if job]
            text = (f"PAGE {operation} on {page} remains unproved under its original U1 operation. "
                    f"Jobs: {json.dumps(identities, sort_keys=True)}. "
                    f"U1 receipt: {json.dumps(reference, sort_keys=True)}. "
                    "Known starts and waits are retained; nothing was restarted or replaced.")
            attention = {"result": result, "text": text, "rule": f"return:{tag}:unknown",
                         "failed_notices": [{"id": job["id"], "job": str(job["rule"]).split(":")[-1],
                                             "receipt": (job.get("evidence") or {}).get("receipt") or {
                                                 "status": "failed", "error": (job.get("evidence") or {}).get("why")}}
                                            for job in notices]}
            _update_evidence(store, row, page_attention=attention)
            return _page_attention_notice(store, row, attention, program=program, now=now)
        return _pending(store, row, result)
    _page_observation_done(store, row, now=now)
    return _close(store, row, act, "done", result, now=now)


def _page_attention_notice(store: Store, row: dict, attention: dict, *, program, now=None):
    """An already classified PAGE attention outcome continues its notices, never rechecking U1's native start."""
    sb = _child_board(store)
    other_pending = False
    for failed in attention.get("failed_notices") or []:
        job_row = return_actions._row(store, failed["id"], by_id=True)
        if job_row is not None:
            _page_failed_notice(store, row, job_row, failed["job"], failed["receipt"], program=program, now=now)
            current = return_actions._row(store, failed["id"], by_id=True) or job_row
            other_pending |= "delivered" not in ((current.get("evidence") or {}).get("notice") or {})
    got = _resume_notice(sb, store, row, program, attention["text"], event=None, rule=attention["rule"], now=now)
    return _pending(store, row, {**attention["result"], "notice": got},
                    owner="conductor" if "delivered" in got and not other_pending else "child")


def _scheduled_page_missing_plan(store: Store, row: dict, act, program: str, key: str, tag: str, *,
                                 now=None) -> str:
    """A scheduled PAGE row whose stored plan names no page or operation ran nothing (contract §6.8): one exact
    notice through the existing wake owner — delivered, this once outcome is proved failed, because nothing ran;
    held or unknown, the row keeps that notice pending, the way ``_page_attention_notice`` does. A matched
    ``page:`` row keeps its own branch."""
    now = time.time() if now is None else now
    sb = _child_board(store)
    text = (f"{program}'s scheduled page {key} could not run: its stored plan names no page or operation. "
            "Nothing was started.")
    got = _resume_notice(sb, store, row, program, text, event=None, rule=f"return:{tag}:failed", now=now)
    if "delivered" in got:
        return _close(store, row, act, "failed",
                      {"why": "its stored plan names no page or operation", "notice": got}, now=now)
    return _pending(store, row, {"why": "its stored plan names no page or operation", "notice": got},
                    owner="conductor" if "delivered" in got else "child")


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


def _started_rows(store: Store, tag: str) -> list[dict]:
    """The per-job start rows already intended under this row's own tag (its child claimed them before its
    effects): ``page:OP:JOB`` for a matched row, ``clock:KEY:JOB`` for a scheduled one."""
    rows = store.read("SELECT * FROM sb_actions WHERE kind='start_seat' AND rule LIKE ? ORDER BY id",
                      (f"{tag}:%",))
    return [{"job": (return_actions._view(r).get("rule") or "").split(":")[-1], "start": r["key"], "row_id": r["id"]}
            for r in rows]


def _receipt_line(receipt) -> dict:
    """Retain U1's exact operation and receipt locators, not a second copy of its journal."""
    if isinstance(receipt, dict):
        return {"operation": receipt.get("operation"), "identity": receipt.get("identity"),
                "journal": receipt.get("journal"), "receipt": (receipt.get("produce") or {}).get("receipt"),
                "outcome": receipt.get("outcome"), "next": receipt.get("next")}
    return {"outcome": "unproved", "evidence": str(receipt)[:300]}


def _finish_page_jobs(store: Store, row: dict, act, started: list, receipt, *, program=None, now=None) -> list[str]:
    """Each per-job ``start_seat`` row is finished from U1's own per-job start receipt (never a guessed refusal
    from an exit code or output text): ``running`` with its native id is done with that id; ``failed`` is a
    supplied failed receipt — its row failed and one retained lane-2 notice; the shipped native owner currently
    supplies no typed failed start. Anything else stays intended with no once outcome, its exact U1 receipt and
    the parent PAGE's continuation. A job U1 started with no row is recorded now, for the counter."""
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
        status, target = job_receipt.get("status"), job_receipt.get("target")
        if fresh["state"] == "failed" and status == "failed":
            _page_failed_notice(store, row, fresh, job, job_receipt, program=program, now=now)
            continue
        if fresh["state"] != "intended":
            continue                                   # already finished: never finished twice
        with store.once(held["start"]) as job_act:
            if status == "running" and target:
                job_act.done("done", {"target": target, "status": status})
                actions.finish(store, fresh, "done", evidence={"target": target, "status": status}, now=now)
                said.append(f"{held['start']}: done with its native id {target}")
            elif status == "failed":
                why = job_receipt.get("error") or "the prepared start was definitely refused"
                job_act.done("failed", {"status": status, "why": why})
                actions.finish(store, fresh, "failed", evidence={"status": status, "why": why}, now=now)
                _page_failed_notice(store, row, fresh, job, job_receipt, program=program, now=now)
                said.append(f"{held['start']}: its supplied failed receipt is retained")
            else:
                _pending(store, fresh, {"outcome": "unknown", "receipt": job_receipt,
                                        "operation_receipt": _receipt_line(receipt)}, owner="PAGE")
                said.append(f"{held['start']}: unproved ({status}); it stays pending with its identity")
    return said


def _page_failed_notice(store: Store, parent: dict, job_row: dict, job: str, receipt: dict, *, program, now=None):
    """Consume a supplied failed receipt without broadening what the real native owner can establish."""
    fresh = return_actions._row(store, job_row["id"], by_id=True) or job_row
    if "delivered" in ((fresh.get("evidence") or {}).get("notice") or {}):
        return
    why = receipt.get("error") or "the supplied start receipt is failed"
    sb = _child_board(store)
    got = _resume_notice(sb, store, parent, program,
                         f"a PAGE job's prepared start was refused ({job}); its supplied receipt is failed: "
                         f"{' '.join(str(why).split())[:160]}. Nothing was replaced.",
                         event=None, rule=f"return:{parent.get('rule')}:{job}", now=now)
    _update_evidence(store, fresh, notice=got, receipt=receipt)
