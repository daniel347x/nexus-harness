"""U2's return lanes on the one Switchboard (contract [ap:YTGG90] §§5.1, 6.1–6.3, 6.7, 6.10–6.11).

What a caller learns:

- ``ReturnLanes(switchboard)`` — the lanes on one board: ``arm`` (one U1 operation's custody: one return watch per
  target — each job, each ``then.waits`` entry, a clock holder when the page starts no worker — each target committing
  only the starts authored on its own return, page rules' target pages planned and ``after: {at}`` rules stored as
  schedule items, keyed by ``(program, operation, label)``, a repeat of the identical request adopting and any change
  under the same identity an input conflict), ``event`` (one handling claim per established
  completion episode, then its own detached ``route_return`` child), ``fire_start`` (a U2 commitment's checks in the
  pass, its start only by its own detached child — never ``_fire``'s synchronous start), ``start_outcome`` (U2's kind
  of the one settlement dispatcher: a completed start opens the next return watch and queues its factual line, never
  the default doorbell), ``status`` (return-status's read-only projection), ``step`` (the pass part) and ``clock``
  (``return_clock``'s own timer case; no due item means no action child).
- The message surface (§§5.3, 6.7), in the caller's own process, never the keeper's pass: ``note`` (one record AP
  in the program's record home under the note's stable invocation key, read back, one pending Mail note keyed
  ``u2:note:CORE:ID``, frozen write-once; a retry adopts both; never a native input), ``prepare_message`` /
  ``take_message`` (``return-message`` / ``return-message-receipt``: the question recorded on one
  ``prepare_message`` action per attachment id — its body ``message_action`` — with the Digest snapshot retired at
  W2-C P3, so no ids attach and none are taken; nothing sent, no second formatter or taken
  writer). ``ReturnEffectError``: an incomplete (exit 3) or refused (exit 4) effect, its receipt for the sender.
- Every U2 queue line (§6.8) — a completed rule, a fired action, a COMMITMENT outcome, a relay recovery pointer, a
  held lane-2 notice, a note pointer — enters a real ``note``/``with_next`` Mail row (``_queue_note``) with a
  deterministic source key (``_line_key``): a repeat of the same source returns the first message's id, kept on its
  receipt, never a second paid line; ``digest.add`` stays a W2-C read-safe no-op.
- The registered checks ``return_outcome_available``, ``return_rule_matches``, ``prepared_target_ready`` and
  ``return_clock_due`` — added to ``checks.CHECKS`` at import, before the rules file loads.
- The watch rows: rule ``return_route``, owner ``conductor:[ap:P]``, one per target; the armed requests, the episode
  claim, its snapshot and the processing cursor live in the row's body (``sb_watches.body``, §5.2). A U2 row never
  carries a ``landing``: its custody is its own body's episode, so the held-landing machinery never routes it through
  the bare resolver.
- ``deliver`` — lane 2's delivery (§6.7): the current Conductor resolved by the engine's qualified answer
  (``meta.rules.acting_conductor`` on a fresh Meta view, in the caller's own process — never the bare ``.conductor``
  field and never ``_resolve``), then the existing wake action and Door. UNKNOWN is held pending on
  the row — never a failed wake and never a death; a Conductor proven not live (or a sealed program) holds its notice
  as a pending Mail note for the successor, the Manager alert remaining ``conductor_gone``'s own route.
- ``reconcile_warmth`` — the armed waits' warmth (§6.9): an adopted program's open deliver-mode return watches held as
  ``watch:ID`` wait claims on its current native Claude Conductor's base (``oc_base_warm.retain_wait`` /
  ``release_wait``), run after ``arm``, at the end of a route child and by the fork lane after its page's execution and
  settlement — never in the keeper's pass.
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
from ..store import ProgNotMigrated, Store
from . import actions, checks, commitments, digest, return_actions, watches
from conductor_return_rules import ReturnRuleError, extract_outcome, match_rule, parse_then, compile_then_start

import json

RETURN_WATCH_RULE = "return_route"        # an adopted return watch on one target (never the ordinary doorbell's)
RETURN_COMMITMENT_RULES = tuple(return_actions.RETURN_COMMITMENT_RULES)   # U2's armed-start rule(s)
RETURN_TIMER_RULES = ("return_clock",)    # U2's scheduled-clock timer rule(s)
EVENTS = ("seat.ended", "leg.changed", "conductor.seated", "action.done")   # the return_route rule's kinds (§6.11)
TAKEN_ON = ("delivered", "pending")        # a native receipt that lets a message-snapshot receipt be taken

LANE3_PROVIDER: str | None = "engine.switchboard.conductor_forks:ForkLane"
                                    # U3's slot (contract §6.10; U3 lock 1AJIEE §5.1): the "module:Class" path U3 P3
                                    # installs. No config file, table, registry, daemon or adoption record of its own;
                                    # explicit off never resolves it, and only an adopted program's return reaches it.

# Test seams (production leaves every one None): the child builds its own board and readers; a test monkeypatches the
# module attribute, never an environment variable or a production switch.
BOARD = None            # store → the child's Switchboard (defaults: the live Seats and Meta on that store)
MAIL_FOR = None         # (store, seats) → that board's Mail, injected by oc_switchboard: this package never imports
                        # engine.msg (Guard 2), so a wake here is committed through the injected mailbox or not at all
TURN_END = None         # session → a ``seat_turn.TurnEnd`` (defaults: ``seat_turn.turn_end``)
NOTE_READER = None      # handle → the note text (defaults: the checks' reader)
POLICY_READER = None    # program → the policy mapping (defaults: U1's own lookup, conductor_bookkeeping._light_context)
PROVIDER_LOADER = None  # switchboard → the lane-3 provider or None (defaults: ``lane3_provider``)
OBSERVATION_FILE = None  # program → the program's returns.jsonl path (defaults: U1's OperationJournal convention
                         # under HOME, §6.12); tests monkeypatch the module attribute, never HOME, never an env var
NOTE_CLIENT = None      # () → the note's async Workflowy client (defaults: oc_common.WorkflowyHTTP)
RECORD_HOME = None      # program → (parent, where): its record home (defaults: oc_steer.program_record_home)

_CORE = re.compile(r"\[?ap:([A-Za-z0-9]+)?]")
NOTE_LINE = "Recorded note from {sender} · {note} · no answer requested."   # contract §6.7's queue line
NOTE_MARK = "🗒️ Note · "                  # the record's title: NOTE_MARK + sender label + " · " + the note id


def _core(handle) -> str | None:
    m = _CORE.search(str(handle or ""))
    return m.group(1).upper() if m else None


def _ap(value) -> str | None:
    """One ``[ap:CORE]`` handle for a mailbox program field (None when the value names no core)."""
    core = _core(value)
    return f"[ap:{core}]" if core else None


# @beacon[
#   id=engine-sb@return_queue_note,
#   slice_labels=opc-engine,opc-addressing,
#   kind=ast,
#   comment=One U2 line queued for a program's Conductor as a real with_next Mail note (P4's digest replacement): a board's own Switchboard._queue_note when it has one, else the injected mailbox's own Mail.send for the SimpleNamespace boards — keyed deterministically when the caller gives no key, the message id returned (0 with no program or mailbox); a pre-cutover mailbox refuses loudly and nothing is queued.,
# ]
def _queue_note(sb, program: str | None, text: str, *, key: str | None = None, about: str | None = None,
                held: bool = False, now: float | None = None, tx=None) -> int:
    """One line for the program's next message: a durable ``note``/``with_next`` Mail row, never a digest row."""
    own = getattr(sb, "_queue_note", None)
    if callable(own):
        return own(program, text, key=key, about=about, held=held, now=now, tx=tx)
    prog = _ap(program)
    mail = getattr(sb, "mail", None)
    if not prog or mail is None:
        return 0
    mail.require_live()
    at = time.time() if now is None else now
    if key is None:
        digest_hex = hashlib.sha256(f"{prog}:{text}:{int(at)}".encode("utf-8")).hexdigest()[:12]
        key = f"sb:note:{_core(prog)}:{digest_hex}"
    row = mail.send(
        key=key, kind="note", when="with_next", sender="engine",
        recipient=f"program:{prog}", program=prog, body=text, about=about,
        authority="system", sender_actor="engine", sender_class="system",
        author_kind="system_notice", wake_landed=False, tx=tx,
    )
    return int(row["id"])


def _line_key(*parts) -> str:
    """One U2 queue line's deterministic source key (contract §5.2, §6.8): ``u2:`` and its source's own identity —
    a route child and its rule, a commitment and its outcome with its cause, a relay watch and its stop generation,
    a notice's wake key, a program's note id. The Mail keeps the first row for a key; a repeat of the same
    source returns that message's id and never a second paid line."""
    return "u2:" + ":".join("-" if p is None else str(p) for p in parts)


def _notice_key(event, rule) -> str:
    """A lane-2 notice's held line key: its wake identity (``actions.key_of('wake', event, rule)``), the same
    identity that keeps the wake itself once."""
    return _line_key("notice", actions.key_of("wake", event, rule=rule))


def _mail_note(store: Store, *, key: str | None = None, row_id: int | None = None) -> dict | None:
    """One live Mail note row by its key or id (the retired digest line's replacement), or None before the mailbox."""
    if store is None:
        return None
    try:
        if not store.read("SELECT 1 FROM sqlite_master WHERE type='table' AND name='msg_messages'"):
            return None
        columns = "id, program, created_at AS at, body AS text, key AS source_key, state, delivered_via"
        rows = (store.read(f"SELECT {columns} FROM msg_messages WHERE id=?", (row_id,)) if row_id is not None
                else store.read(f"SELECT {columns} FROM msg_messages WHERE key=?", (key,)))
    except Exception:  # noqa: BLE001 — an unreadable store has no line
        return None
    return dict(rows[0]) if rows else None


class ReturnEffectError(RuntimeError):
    """A U2 verb whose effect is incomplete or unknown (``exit 3``: its receipt names what landed and how the same
    identity reconciles it) or definitely refused (``exit 4``). The request itself was well formed — malformed input
    stays a ``ReturnRuleError`` (``exit 2``)."""

    def __init__(self, message: str, *, receipt: dict, failed: bool = False):
        super().__init__(message)
        self.receipt = {**receipt, ("failed" if failed else "incomplete"): message}
        self.exit = 4 if failed else 3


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


def _names_target(rule: dict, label, arm: dict | None = None) -> bool:
    """Whether an authored rule's ``after`` names this returning target (contract §6.2): ``job:KEY`` a job of the
    arming operation, ``wait:KEY`` an entry of ``then.waits``, ``rule:ID`` the worker an earlier rule's start
    produced. A rule acts only on its own target's return; a clock rule is scheduled, never matched on a return."""
    after = (rule or {}).get("after") or {}
    kind, label = after.get("kind"), str(label or "")
    if kind == "job":
        return label == f"job:{after.get('key')}" or (
            not label.startswith(("wait:", "rule:")) and ((arm or {}).get("target") or {}).get("job") == after.get("key"))
    if kind == "wait":
        return label == f"wait:{after.get('key')}"
    if kind == "rule":
        return label == f"rule:{after.get('id')}"
    return False


def _unclean_end(snapshot: dict) -> str | None:
    """Why the awaited episode's end cannot carry a lane-1 outcome, or None: an attention end (a crash, an error
    result, an input that never completed) satisfies no rule, whatever its last line says; lane 2 names it. There is
    no separate ``failed`` phase to read: a failed turn is an attention end of the one card/1."""
    native = (snapshot or {}).get("native") or {}
    raw = native.get("raw_phase") or native.get("phase")
    if raw != "attention" or ((snapshot or {}).get("identity") or {}).get("kind") == "relay":
        return None
    error = native.get("error") if isinstance(native.get("error"), dict) else {}
    detail = " ".join(str(error.get("text") or "; ".join(native.get("reasons") or [])).split())[:160]
    return f"the awaited episode ended in {raw}" + (f" ({detail})" if detail else "") + \
        "; a lane-1 rule runs only on a clean end"


def _clock_rules(then: dict) -> list[dict]:
    """The authored clock rules that are scheduled (an ``after: {at}`` page or start, contract §6.8)."""
    return [rule for rule in (then or {}).get("rules") or []
            if rule["after"].get("kind") == "clock" and rule["action"]["kind"] in ("page", "start")]


def _wait_targets(then: dict) -> list[dict]:
    """The parsed ``then.waits`` entries as arming targets labelled ``wait:KEY`` (contract §6.2): each carries the
    arms of the rules that name it; an omitted bound keeps U1's 3000 seconds for a seat, 6900 for a relay."""
    out = []
    for wait in (then or {}).get("waits") or []:
        target = dict(wait.get("target") or {})
        default = 6900 if target.get("kind") == "relay" else 3000
        out.append({**target, "label": f"wait:{wait['key']}", "max_s": wait.get("max_s") or default})
    return out


def _establish_session(store: Store, w: dict, arm_keys: list, e: dict) -> dict:
    """A started worker's seat watch opened before its native session was known (its start's reply named none)
    carries that session once the worker's own turn end on the socket it names establishes it — the event's session on
    that exact socket, never a guess from another; a socket-fallback wait keeps no session. → the watch as it stands."""
    subject = _core(e.get("subject")) or str(e.get("subject") or "").upper()

    def fill(target):
        target = dict(target or {})
        if target.get("kind", "seat") == "seat" and not target.get("session") and target.get("socket") \
                and _core(target["socket"]) == subject:
            return {**target, "session": e["session"]}, True
        return target, False
    fields, arms = {}, dict(w.get("return_arms") or {})
    for key in arm_keys:
        target, filled = fill(arms[key].get("target"))
        if filled:
            arms[key] = {**arms[key], "target": target}
            fields["return_arms"] = arms
    target, filled = fill(w.get("return_target"))
    if filled:
        fields["return_target"] = target
    return (watches.update(store, w["id"], **fields) or w) if fields else w


# @beacon[
#   id=engine-sb@return_plan_page,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=A page rule's target page planned (contract YTGG90 §6.2 page; WorkOrder 6JAY76 W4): read through the one note reader and U1's own parser (parse_return_page), never executed — its U1 operation id (run.id), its input digest (the sha256 U1 takes of the exact note) and its jobs with the sockets the page names (existing: its handle; self: the page; create and relay: none until U1 runs). The arming stores it beside the rule; the PAGE runs, counts and labels under it, never the arming page's identity. An unreadable or unparsed page is a named unplanned reason, planned again in the child that fires it.,
# ]
def _plan_page(sb, page: str) -> dict:
    """The complete already-authored U1 return page, planned: ``{page, operation, input_sha256, jobs: [{key, mode,
    socket}]}``, or ``{page, unplanned}`` naming why it could not be read or parsed. Nothing is executed."""
    try:
        note = _note(sb, page)
        import conductor_bookkeeping as bookkeeping
        run = bookkeeping.parse_return_page(note, page)["run"]
        digest_of = bookkeeping._digest(note)
    except Exception as error:  # noqa: BLE001 — an unplanned page is a named reason, planned again at its firing
        return {"page": page, "unplanned": f"{type(error).__name__}: {' '.join(str(error).split())[:200]}"}
    jobs = []
    for descriptor in run["next"] if isinstance(run["next"], list) else [run["next"]]:
        mode = descriptor.get("mode")
        socket = descriptor.get("handle") if mode == "existing" else page if mode == "self" else None
        jobs.append({"key": descriptor.get("key", "main"), "mode": mode, "socket": socket})
    return {"page": page, "operation": run["id"], "input_sha256": digest_of, "jobs": jobs}


def _page_rule_plans(sb, then: dict) -> dict:
    """Every page rule of one arming request planned once per page → ``{rule id: plan}`` (contract §6.2)."""
    plans, by_page = {}, {}
    for rule in (then or {}).get("rules") or []:
        if rule["action"]["kind"] != "page":
            continue
        page = rule["action"]["page"]
        if page not in by_page:
            by_page[page] = _plan_page(sb, page)
        plans[rule["id"]] = by_page[page]
    return plans


def _receipt_session(output) -> str | None:
    """The session a start's own receipt names (the launcher's Contract C receipt, its last stdout line), or None."""
    try:
        from oc_receipt import read_receipt
        got = read_receipt(output if isinstance(output, str) else None)
    except Exception:  # noqa: BLE001 — an unreadable receipt names nothing; the turn end names it later
        return None
    session = got.get("session") if isinstance(got, dict) else None
    return session if isinstance(session, str) and session else None


def _matched_episode(store: Store, cid) -> dict | None:
    """The completed return whose authored rule matched and fired this commitment (``awaits.commitment``), across the
    program's return watches, closed rows included — the only standing on which a re-armed U2 start may fire again."""
    for r in store.read("SELECT * FROM sb_watches WHERE rule=?", (RETURN_WATCH_RULE,)):
        for episode in _episode_records(watches.view(r)).values():
            if (episode.get("awaits") or {}).get("commitment") == cid:
                return episode
    return None


def _child_board(store: Store):
    """The action child's own board (its Meta, its Seats, its Door): ``BOARD`` (tests) replaces it. ``Switchboard``
    is imported here: the package's own module is still loading when this module is imported. ``MAIL_FOR`` (injected
    by ``oc_switchboard``; this package never imports ``engine.msg``, Guard 2) gives it the mailbox its wakes are
    committed on, so a lane-2 wake is queued instead of dropped."""
    if BOARD is not None:
        return BOARD(store)
    from ..meta import Meta
    from ..seats import Seats
    seats = Seats(store)
    from . import Switchboard
    board = Switchboard(store, seats, Meta(store, seats))
    if MAIL_FOR is not None:
        board.mail = MAIL_FOR(store, seats)      # the setter propagates the one address to the watches
    return board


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
#   comment=U2's ordered matching check (contract YTGG90 §6.11): for the returning target only the rules whose after names it (job:KEY, wait:KEY, rule:ID), the first authored match on the persisted snapshot with the ledger of the other matching ids; an attention end, no match or an unavailable source names lane 2 with its reason — never an invented outcome.,
# ]
def return_rule_matches(ctx: checks.Ctx) -> checks.Check:
    """The first authored match on the persisted snapshot among the rules naming this target, or the honest lane-2
    reason."""
    w = _watch_of(ctx)
    if w is None:
        return checks.Check(False, "no claimed return watch is on this context")
    episode = w.get("episode") or {}
    snapshot = episode.get("snapshot") or {}
    if not snapshot:
        return checks.Check(False, "its evidence snapshot is not gathered yet")
    unclean = _unclean_end(snapshot)
    matched, unmatched = [], []
    for label, arm in sorted((w.get("return_arms") or {}).items()):
        for rule in arm.get("then", {}).get("rules") or []:
            if not _names_target(rule, arm.get("label") or label, arm):
                continue
            if unclean:
                unmatched.append(f"{label}: {unclean}")
                continue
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
#   comment=U2's scheduled-clock check (contract YTGG90 §6.8, §6.11): a stored instant that came due and is not yet fired, while the program's switch is on — read only from the store's stored instant, claim and switch state; no due item means no action child. A Manager's word since arming never hides an item here: it reaches its firing, where the start's own checks (or, for a PAGE, the same suspending-steer reading) suspend it visibly.,
# ]
def return_clock_due(ctx: checks.Ctx) -> checks.Check:
    """A due, unfired scheduled item; the store is the only source."""
    items = due_items(ctx.store, ctx.program, ctx.now)
    return checks.Check(bool(items), "; ".join(f"{i.get('key')} due since {i.get('at')}" for i in items) or
                        "no scheduled item is due")


def due_items(store: Store, program: str | None, now: float) -> list[dict]:
    """The stored schedule's due items for one program (or every program when None): waiting, past its instant, its
    switch on. A suspending steer since arming is decided at the item's firing (``ReturnLanes.clock``), never by
    skipping it here (W5)."""
    found = []
    for w in watches.live(store):
        if w.get("rule") != RETURN_WATCH_RULE:
            continue
        core = _core(w.get("program"))
        if program is not None and core != _core(program):
            continue
        rows = _switch(store)
        if _switch_off(rows, w.get("program")):
            continue
        for key, item in sorted((w.get("scheduled") or {}).items()):
            if item.get("state") != "waiting" or float(item.get("at") or 0) > now:
                continue
            found.append({**item, "key": key, "watch": w["id"], "program": w.get("program")})
    return found


def _scheduled_of(store: Store, cid) -> dict | None:
    """The scheduled item whose start commitment is ``cid`` (closed watches included) → the item with its ``key``
    and ``watch``, or None."""
    for r in store.read("SELECT * FROM sb_watches WHERE rule=?", (RETURN_WATCH_RULE,)):
        w = watches.view(r)
        for key, item in (w.get("scheduled") or {}).items():
            if item.get("commitment") == cid:
                return {**item, "key": key, "watch": w["id"], "program": w.get("program")}
    return None


def _switch(store: Store) -> dict:
    """The switch by canonical scope: ``manager`` for the global row, ``program:[ap:P]`` for each program."""
    return {_norm_scope(r["scope"]): (r["off"], r["opted_in"]) for r in store.read("SELECT * FROM sb_switch")}


def _switch_scope(program) -> str:
    """The row a program's switch lives on: canonical ``program:[ap:P]``, or ``manager`` for the global row."""
    core = _core(program)
    return f"program:[ap:{core}]" if core else "manager"


def _norm_scope(raw) -> str:
    """One stored scope in canonical spelling: ``*``/``manager`` is manager, a program spelling becomes
    ``program:[ap:P]``, anything else (a pre-P6 bare core row) is kept as it reads."""
    text = str(raw or "").strip()
    if text in ("*", "manager"):
        return "manager"
    core = _core(text)
    return f"program:[ap:{core}]" if core else text


def _switch_off(rows: dict, program) -> bool:
    """One program's off, global or its own; a pre-P6 bare-core row still answers for its program."""
    mine = rows.get(_switch_scope(program))
    if mine is None:
        mine = rows.get(_core(program) or "")
    return bool((mine or (0, 0))[0] or rows.get("manager", (0, 0))[0])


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
#   comment=The one code-owned slot's resolver (contract YTGG90 §6.10; U3 lock 1AJIEE §5.1): one construction of the "module:Class" LANE3_PROVIDER names (U3's engine.switchboard.conductor_forks:ForkLane) with the board; an emptied slot (None) means no provider, every such return to lane 2. Runs only in the action child, only at the no-rule boundary, only after explicit off is ruled out; an import or construction failure routes to lane 2 with its reason (the boundary catches it).,
# ]
def lane3_provider(switchboard):
    """The lane-3 provider, or None: the slot's ``module:Class``, constructed with the board."""
    if not LANE3_PROVIDER:
        return None
    import importlib
    module_name, _, class_name = LANE3_PROVIDER.rpartition(":")
    module = importlib.import_module(module_name)
    return getattr(module, class_name)(switchboard)


def _series_state(series: str, *, store: Store | None = None) -> dict:
    """The relay series' own typed state (contract §4.3): Room's relay projection over the caller's store — the
    child and the pass read it through the one store owner, never a series JSON file, a duplicate SQL reader or an
    ``oc_relay`` import. ``LookupError`` when the series does not exist; ``RuntimeError`` while the relay records
    are not migrated, so the pass records "nothing decided" and routes nothing."""
    import importlib
    room = importlib.import_module("engine.room")    # the §9 seam: this package imports no engine.room itself
    try:
        if store is not None:
            answer = room.Room.over(store).relay_status(series)
        else:
            with Store.reader() as reader:
                answer = room.Room.over(reader).relay_status(series)
    except room.RelayNotMigrated as error:
        raise RuntimeError(f"the relay records are not migrated yet: {error}") from error
    failure = answer.get("error") or {}
    if failure.get("code") == "not_found":
        raise LookupError(failure.get("message") or f"relay series not found: {series}")
    if failure:
        raise RuntimeError(f"{series}'s state could not be read ({failure.get('code')}: {failure.get('message')})")
    data = answer.get("data")
    if not isinstance(data, dict):
        raise RuntimeError(f"{series}'s state projected nothing")
    return data


def _series_owner_alive(state) -> bool:
    """Whether the series' recorded owner is that same live process (contract §4.3): Room's projected
    ``owner_alive`` when the state carries it, else the raw owner triple through the one ``proc_witness`` reading.
    A record with no boot id never claims a live owner."""
    if not isinstance(state, dict):
        return False
    if "owner_alive" in state:
        return bool(state["owner_alive"])
    pid, start, boot = state.get("owner_pid"), state.get("owner_start"), state.get("owner_boot_id")
    if pid is None or not boot:
        return False
    from proc_witness import witness_matches
    return witness_matches({"pid": pid, "start_ticks": start, "boot_id": boot}) is True


def _policy_map(program: str):
    """The program's policy mapping, read fresh here in the action child through U1's own O(1) lookup
    (``conductor_bookkeeping._light_context``: the quick policy, else the root note's ``policy:``, else the page
    ConductorState's ``stage_configuration`` names) — never the root note alone, never a copy stored at arming.
    → (policy or None, why)."""
    if POLICY_READER is not None:
        try:
            return POLICY_READER(program), ""
        except Exception as error:  # noqa: BLE001 — an unreadable policy routes to lane 2 with that reason
            return None, f"{type(error).__name__}: {error}"
    import asyncio

    def read():
        from conductor_bookkeeping import BookkeepingRuntime, _light_context
        from oc_seal import SealClient as Workflowy

        async def go():
            async with Workflowy() as wf:
                runtime = BookkeepingRuntime(wf)
                if getattr(runtime, "_IS_REAL_BOOKKEEPING_RUNTIME", False):
                    # The O(1) SQLite read, never the retired inventory seam; a monkeypatched
                    # double (a function factory, not this class) keeps its own legacy path.
                    runtime.engine_authority = True
                return (await _light_context(program, runtime)).get("policy")
        return asyncio.run(go())
    try:
        return read(), ""
    except Exception as error:  # noqa: BLE001 — the boundary routes the reason, never a guessed policy
        return None, f"{type(error).__name__}: {' '.join(str(error).split())[:160]}"


def _is_off(dial) -> bool:
    """``off`` is the string or YAML's false (an unquoted ``conductor_fork: off`` parses to False); scoped or unknown
    forms go to an installed provider as data (contract §6.10, U2-F6)."""
    return dial is False or (isinstance(dial, str) and dial.strip().lower() == "off")


# --------------------------------------------------------------------------- the armed waits' warmth (§6.9)

def _wait_claims(warmer, core: str) -> dict:
    """This program's wait claims in the warmer's own per-base records → {base: {wait_id, …}} (read only; the
    warmer's files are the claims' one home)."""
    found: dict = {}
    root = warmer.state_root()
    for path in sorted(root.glob("*.json")) if root.is_dir() else ():
        if path.name == "config.json":
            continue
        try:
            row = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for wait_id, claim in ((row.get("waits") or {}) if isinstance(row, dict) else {}).items():
            if isinstance(claim, dict) and _core(claim.get("program")) == core and row.get("base"):
                found.setdefault(row["base"], set()).add(wait_id)
    return found


# @beacon[
#   id=engine-sb@return_reconcile_warmth,
#   slice_labels=opc-engine,opc-claude-seats,
#   kind=ast,
#   comment=The one warmth reconciler for an adopted program's armed waits (contract YTGG90 §6.9): its open deliver-mode return watches are retained as wait claims (watch:ID) on the base of its current native Claude Conductor (acting_conductor on the indexed view), through oc_base_warm.retain_wait; claims on any other base, or for a closed watch, are released through release_wait. UNKNOWN moves nothing; no live Conductor releases all; an OpenCode or Antigravity Conductor is not applicable. Called (through _warm, never failing its caller) after ReturnLanes.arm, at the end of a route child and by the fork lane after its page's execution and settlement, never in the keeper's pass; retain_wait never reactivates an owner-released base (an explicit arm is the only re-entry).,
# ]
def reconcile_warmth(sb, program: str, *, now: float | None = None) -> dict:
    """One program's wait claims made to match its open deliver-mode return watches on its current native Claude
    Conductor (contract §6.9) → ``{base, retained, released}`` (or ``{unknown}`` / ``{maintenance}``). Several watches
    share one base and release independently; releasing the last claim never stops an independently retained fork
    base (``release_wait``); a hand-over moves the claims at the next arm or route child, never pinging the old id."""
    import oc_base_warm as warmer
    core = _core(program)
    if not core:
        return {"unknown": "no program core"}
    wanted = {f"watch:{w['id']}" for w in watches.live(sb.store)
              if w.get("rule") == RETURN_WATCH_RULE and _core(w.get("program")) == core
              and w.get("mode") == "deliver" and w.get("state") != "closed"}
    try:
        reading = acting_conductor(sb.meta.program(f"[ap:{core}]"))
    except Exception as error:  # noqa: BLE001 — an unread registry is UNKNOWN: nothing moves
        return {"unknown": f"its registry could not be read ({type(error).__name__})"}
    current, why = reading
    if current is None and reading.status == ConductorStatus.UNKNOWN:
        return {"unknown": why}
    base = (current or {}).get("session")
    native = bool(base and str(base).startswith("cc-"))
    claims = _wait_claims(warmer, core)
    released, retained = [], []
    for other, ids in sorted(claims.items()):
        for wait_id in sorted(ids):
            if not native or other != base or wait_id not in wanted:
                warmer.release_wait(other, wait_id=wait_id, now=now)
                released.append({"base": other, "wait": wait_id})
    if not native:
        return {"base": base, "released": released, "retained": [],
                **({"maintenance": warmer.NOT_APPLICABLE} if base else {"why": why})}
    import oc_backend
    host = _WarmHost(oc_backend.host_socket())
    for wait_id in sorted(wanted - claims.get(base, set())):
        row = warmer.retain_wait(base, wait_id=wait_id, host=host, program=f"[ap:{core}]",
                                 owner=f"conductor:[ap:{core}]", now=now)
        retained.append({"base": base, "wait": wait_id, "active": row.get("active")})
    return {"base": base, "retained": retained, "released": released}


class _WarmHost:
    """The host handle ``retain_wait`` records: only its socket path (the warmer's own tick connects later)."""

    def __init__(self, socket_path):
        self.socket_path = socket_path


def _warm(sb, program, *, now=None) -> None:
    """The reconciler where a caller's own work must never fail on it (a failed warmth observation never prevents a
    real job or return)."""
    try:
        reconcile_warmth(sb, program, now=now)
    except Exception:  # noqa: BLE001 — warmth is maintenance, never a gate
        pass


# --------------------------------------------------------------------------- the lanes

# @beacon[
#   id=engine-sb@ReturnLanes,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=U2's return lanes on one board (contract YTGG90 §§5.1, 6.7, 6.8, 6.11): arm() and custody updates merge inside the existing short Store transaction; each target (a job, a then.waits entry, or the worker a rule:ID start or PAGE produced, armed once that start is established on its native session) commits only the starts authored on its own return, $event_session bound to its session; each page rule's target page is planned at arming (its operation id, input digest and jobs stored); an authored after:{at} rule is stored once per rule as a waiting schedule item on its own arm's watch (a page that starts no worker arms a clock holder for it; a start's commitment armed with no after-session, never in the arm record's commitments map; suspended or held at its firing, confirm or resume fires it once under the same key). A start (matched or scheduled) or a scheduled PAGE suspended at its firing by a Manager's or Dan's word wakes its Conductor once through the qualified delivery (_tell, keyed by its commitment or item, state and cause), as the engine's own suspension does; while off its line is queued. A return_start commitment fires only from its matched rule (route_action) or, re-armed, after that match (rearmed) — never on a raw turn end. event() keeps a mirrored watch to its would-have record and records a later armed completion beside a busy route or another candidate in the same return_episodes history; the child compares its witness before promotion. The existing pass dispatches retained claims, notices and due scheduled items through their original children, with no new queue or poller; an item that cannot run is one visible lane-2 notice. An arm racing closure joins a live watch or opens its successor; a watch holding a waiting item stays open. Every U2 queue line enters _queue_note with its deterministic source key (_line_key), its message id kept on the receipt. note, prepare_message and take_message are the message surface's verbs. Native and Workflowy I/O stay outside custody transactions.,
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
        receipts}. An operation with no targets, explicit waits or scheduled starts acknowledges empty custody;
        a clock-only operation acknowledges its synthetic clock target. A changed identity raises input_conflict."""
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
        if not isinstance(targets, list):
            raise ReturnRuleError("The arming request names no target.", code="malformed_rule", field="targets")
        jobs = [{"key": t.get("job")} for t in targets if isinstance(t, dict) and t.get("job") is not None]
        then = parse_then(request.get("then"), jobs=jobs)          # the grammar refused before any effect
        targets = [*targets, *_wait_targets(then)]   # each then.waits entry is a watched target of its own
        if not targets and _clock_rules(then):       # a page that starts no worker: its clock rules' own custody
            targets = [{"kind": "clock", "label": "clock"}]
        on_return = request.get("on_return")
        if on_return is not None and not isinstance(on_return, dict):
            raise ReturnRuleError("on_return is opaque JSON-compatible data, not prose.", code="malformed_rule",
                                  field="on_return")
        watches_made, commitments_made, receipts = [], [], []
        opened, pages = [], None
        for target in targets:
            label = str((target or {}).get("label") or f"job:{(target or {}).get('job')}")
            key = f"{operation}:{label}"
            existing = self._arm_record(program, target, key)
            if existing is None and pages is None:   # each page rule's target page planned once, at arming (§6.2)
                pages = _page_rule_plans(self.sb, then)
            record = {"schema_version": 1, "operation": operation, "page": page, "input_sha256": input_sha,
                      "label": label, "target": target, "then": then, "on_return": on_return,
                      "max_s": (target or {}).get("max_s"), "armed_at": now, "armed_by": by,
                      "pages": pages or {}}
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
            made["receipt"] = len(receipts)                    # its own receipt row, whatever was adopted around it
            opened.append(made)
            watches_made += made["watches"]
            receipts.append({"armed": key, "watch": made["watch"]})
        for made in opened:                                   # commitments after every record is written: each
            made_now = self._commit_then(made, by=by, now=now)  # target commits the starts authored on its own return
            commitments_made += made_now["commitments"]
            made["commitment_map"] = made_now["commitment_map"]
            receipts[made["receipt"]]["commitments"] = made_now["commitment_map"]
        _warm(self.sb, program, now=now)           # §6.9: the acknowledged watches keep its Conductor warm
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
        target_name = series or session or socket or (f"clock:{record['operation']}" if kind == "clock"
                                                      else f"job:{t.get('job')}")   # a clock holder: no worker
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

    def _commit_then(self, made: dict, *, by: str, now: float, clock: bool = True) -> dict:
        """One target's authored starts as commitments and its authored clock rules as stored schedule items, after
        every arm record of the request is written: only the starts whose ``after`` names this target (``job:KEY``,
        ``wait:KEY``, or the ``rule:ID`` label of a worker an earlier start produced), each with this target's
        session as its after-session — and so as its ``$event_session``; a ``rule:ID`` start is committed onto its
        producer's started worker at that start's hand-off, never before its id exists; an ``after: {at}`` rule is
        stored once per authored rule (contract §6.8), a start's commitment kept out of the arm record's commitments
        map so a matched return can never fire it (``clock`` False: a chained arm, whose request already scheduled
        them)."""
        record, program = made["record"], made["program"]
        label = record.get("label")
        after_session = (record.get("target") or {}).get("session")
        commitment_map, clock_commitments = {}, []
        for rule in record["then"].get("rules") or []:
            if rule["after"].get("kind") == "clock":
                if clock and rule["action"]["kind"] in ("page", "start"):
                    cid = self._schedule_authored_clock(program, record, rule, by=by, now=now,
                                                        watch=made.get("watch"))
                    if cid is not None:
                        clock_commitments.append(cid)
                continue          # a clock rule of action none/wake/rearm keeps today's behaviour: never scheduled
            if rule["action"]["kind"] != "start" or not _names_target(rule, label, record):
                continue
            cid = self._commit_start(program, rule, after=after_session, by=by, now=now)
            commitment_map[rule["id"]] = cid
        if commitment_map:
            self._merge_arm(record, commitments=commitment_map)
        return {"commitments": [*commitment_map.values(), *clock_commitments],
                "commitment_map": commitment_map}

    def _merge_arm(self, record: dict, **fields) -> None:
        """Merge this arm's fields against committed custody, without replacing another writer's arms."""
        key = record.get("arm_key") or f"{record['operation']}:{record['label']}"
        with self.store.write("sb"):
            for w in watches.live(self.store):
                arms = w.get("return_arms") or {}
                if key in arms:
                    arms[key] = {**arms[key], **fields}
                    watches.update(self.store, w["id"], return_arms=arms)
                    return

    def _commit_start(self, program: str, rule: dict, *, after, by: str, now: float) -> int:
        """One authored start as a Switchboard commitment (contract §6.2): compiled through U1's real owner, one live
        commitment per socket; an identical existing arrangement is joined, a conflicting one refused. ``after`` is
        its target's established session, and so ``$event_session`` (the returning pre-pass id). The commitment keeps
        no watch of its own and never fires on a raw turn end: only its rule, matched on its target's completed
        return (``route_action``), fires it; the return watch on that target outlives it — a failed start must never
        close the return watch."""
        action = rule["action"]
        refs = {"socket": action["socket"], "program": program, "page": None}   # $page is not a start token of U1's
        if after:                                                               # list
            refs["event_session"] = after
        compiled = compile_then_start(rule, refs=refs)
        parsed = compiled.get("parsed") or {}
        agent = parsed.get("agent")
        parent_seat = parsed.get("parent_seat") or None
        seat_kind = "helper" if (parsed.get("helper") or parent_seat) else "seat"
        pinned_model = parsed.get("model") or None
        model_pinned = bool(pinned_model)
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
                             seat_kind=seat_kind, parent_seat=parent_seat, model_pinned=model_pinned,
                             pinned_model=pinned_model,
                             body={"after": after, "author_socket": None, "rule_id": rule["id"]})
        return c["id"]

    def _schedule_authored_clock(self, program: str, record: dict, rule: dict, *, by: str, now: float,
                                 watch: int | None = None) -> int | None:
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
        if action["kind"] == "page":                  # the target page's own plan: its PAGE runs under it (W4)
            item["plan"] = (record.get("pages") or {}).get(rule_id) or {"page": action["page"]}
        self.schedule(program, key, item, now=now, watch=watch)
        return commitment

    def schedule(self, program: str, key: str, item: dict, *, now: float | None = None,
                 watch: int | None = None) -> dict:
        """One scheduled clock start, stored on the program's return watch (contract §6.8) — ``watch``, its own arm's
        watch (a clock holder's included), when it is live: the instant, its claim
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
            target = next((w for w in live if w["id"] == watch), None) or next(iter(live), None)   # its own arm's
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
        A mirrored watch keeps only its would-have record (no claim, no child). A started worker's watch whose
        session was not yet known takes it from the worker's own turn end on that socket.
        """
        with self.store.write("sb"):
            rows = self.store.read("SELECT * FROM sb_watches WHERE id=?", (w["id"],))
            if not rows:
                return []
            w = watches.view(rows[0])
            if w.get("state") == "closed" or (w.get("return_target") or {}).get("kind") == "relay":
                return []
            if e.get("kind") == "action.done" and e.get("action") in ("start_seat", "run_return_start"):
                return []                           # a start's own record names its socket; it is never its return
            if w.get("mode") == "mirror":           # stage 1: what it would have done, and nothing else
                done = actions.would(self.store, "route_return", event=e["id"], rule=f"watch:{w['id']}",
                                     program=w.get("program"), target=str(w.get("target")),
                                     why="mirrored (stage 1)", now=now)
                return [f"{w.get('program') or w.get('target')}: {w.get('target')} returned: would have routed it "
                        f"(mirrored)"] if done else []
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
            if e.get("kind") == "seat.ended" and e.get("session"):
                w = _establish_session(self.store, w, arm_keys, e)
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
        """A U2 commitment at its firing (its matched rule, its scheduled instant, or re-armed after either; contract
        §§6.8, 6.11): its own checks, then its start dispatched to its detached ``run_return_start`` child — the pass
        never starts a seat. A Manager's or Dan's word since arming suspends it and wakes its Conductor once, as the
        engine's own suspension does (§7); switched off, it is suspended with its line queued."""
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
        if failed == "no_manager_steer_since":    # the engine's own suspension wakes its Conductor (§7): so does U2's
            return self._not_started(c, "suspended", f"{failed}: {check.found}", self.sb.rules.text(
                "suspended", commitment=c["label"], n=c["id"], why=f"a Manager's word reached the program "
                                                                  f"({check.found})"), cause, now, wake=True)
        return self._not_started(c, "held" if failed == "report_says_clear" else "failed", f"{failed}: {check.found}",
                                 self.sb.rules.text(rule.fail_text, author=c.get("author_socket") or c.get("after"),
                                                    target=target, check=failed, found=check.found), cause, now)

    def rearmed(self, c: dict, e: dict, now: float, world: dict) -> list[str]:
        """A U2 commitment armed again (confirm, resume): it fires again only when its own rule already matched its
        own target's completed return (``_matched_episode``), through ``fire_start``'s checks — never from a raw turn
        end. A scheduled start whose firing its checks suspended or held fires once more under the same scheduled
        key (its item moves from suspended or held to fired exactly once, then ``fire_start`` runs the checks again);
        one not yet due, or already fired, waits for its instant or does nothing."""
        if _matched_episode(self.store, c["id"]) is not None:
            return self.fire_start(c, {"id": e.get("id"), "kind": e.get("kind")}, e, now, world)
        if not c.get("after"):
            item = _scheduled_of(self.store, c["id"])
            if item is None or item.get("state") not in ("suspended", "held"):
                return []
            if not self._mark_scheduled(item, "fired", now=now, from_states=("suspended", "held"), refired_at=now,
                                        refired_by=e.get("id")):
                return []
            said = self.fire_start(c, {"id": e.get("id"), "kind": "timer.fired"}, e, now, world)
            self._reflect_scheduled(item, c, now=now)
            return [f"{c['label']}: its scheduled item {item['key']} fires again", *said]
        return [f"{c['label']}: armed again; its rule has not matched its own target's return, so nothing fires"]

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
        its own watch released, the next return watch on the started worker — on its native session when the start
        named it (an adopted session, or the start receipt's), else on its socket until the worker's own turn end
        names it — the factual line in the digest, and the rules authored ``after: rule:ID`` on this start armed onto
        that watch (one arm labelled ``rule:ID``, their starts committed with the worker's session as after-session)."""
        rule = self.sb.rules.rules.get(c["rule"])
        target = f"[ap:{c['socket']}]"
        ev = action.get("evidence") or {}
        adopted = ev.get("adopted")
        session = adopted or _receipt_session(ev.get("output"))
        how = "" if not adopted else (f" ({adopted} was already on its socket: adopted, never a second start)"
                                      if ev.get("why") else f" (its start's reply was lost; {adopted} on its socket "
                                                            "confirms the start)")
        chained = self._chained_arm(c, session, target, now=now)
        with self.store.write(("sb", "msg")) as tx:
            current = commitments.get(self.store, c["id"])
            if not current or current["state"] != "armed":
                return []
            commitments.change(self.store, c["id"], "fired", reason=f"adopted {adopted}" if adopted else "started",
                               now=now)
            self.sb._release(c, now)
            w = watches.open_row(self.store, target=session or target, program=c["program"],
                                 owner=f"conductor:{c['program']}",
                                 mode="deliver" if self.sb.opted_in(c["program"]) else "mirror", by=c["label"],
                                 rule=RETURN_WATCH_RULE, now=now)
            fields = {}
            if not w.get("episode"):
                fields["return_target"] = {"kind": "seat", "session": session, "series": None, "socket": target,
                                           "job": None, "input_id": None}
            if chained is not None:
                fields["return_arms"] = {**(w.get("return_arms") or {}), chained["key"]: chained["record"]}
            if fields:
                w = watches.update(self.store, w["id"], **fields) or w
            did = _queue_note(self.sb, c["program"], self.sb.rules.text(
                rule.text, time=time.strftime("%H:%M", time.gmtime(now)), author=c.get("author_socket")
                or c.get("after"), target=target, agent=c.get("agent"), commitment=c["label"]) + how, now=now,
                key=_line_key("commitment", c["id"], "started"), tx=tx)
        said = [f"{c['label']}: started {target} on {c.get('agent')}; its return is watched by the return loop "
                f"(digest {did})"]
        if chained is not None:                      # its own rules' starts, committed outside the custody write
            made = {"watch": w["id"], "watches": [w["id"]], "record": chained["record"], "program": c["program"]}
            try:
                got = self._commit_then(made, by=c["label"], now=now, clock=False)
                said.append(f"{chained['key']}: armed on {session or target} "
                            f"({len(got['commitments'])} chained start(s))")
            except Exception as error:  # noqa: BLE001 — the arm stays; a matched rule with no commitment is lane 2
                why = " ".join(str(error).split())[:200]
                did = _queue_note(self.sb, c["program"],
                                  f"{chained['key']}'s chained start could not be armed on {target}: {why}. Its rule "
                                 "reaches you as an ordinary return.", now=now,
                                 key=_line_key("commitment", c["id"], "chain-unarmed"))
                said.append(f"{chained['key']}: its chained start could not be armed ({why}; digest {did})")
        return said

    def _chained_arm(self, c: dict, session, target: str, *, now: float) -> dict | None:
        """The arm a ``rule:ID`` chain needs on the worker this commitment started (contract §6.2: its watch is created
        when that start is established, never before its id exists): the producing arm record — the one whose
        commitments map names this commitment, closed watches included — and its rules authored ``after: rule:ID``;
        None when no rule names this start. Read only; the caller writes it."""
        rule_id = c.get("rule_id")
        if not rule_id:
            return None
        for r in self.store.read("SELECT * FROM sb_watches WHERE rule=?", (RETURN_WATCH_RULE,)):
            w = watches.view(r)
            if _core(w.get("program")) != _core(c.get("program")):
                continue
            for rec in (w.get("return_arms") or {}).values():
                if (rec.get("commitments") or {}).get(rule_id) != c["id"]:
                    continue
                label = f"rule:{rule_id}"
                if not any(_names_target(rule, label) for rule in (rec.get("then") or {}).get("rules") or []):
                    return None
                record = {"schema_version": 1, "operation": rec.get("operation"), "page": rec.get("page"),
                          "input_sha256": rec.get("input_sha256"), "label": label,
                          "target": {"kind": "seat", "session": session, "socket": target, "label": label},
                          "then": rec.get("then"), "on_return": rec.get("on_return"), "max_s": rec.get("max_s"),
                          "armed_at": now, "armed_by": c["label"], "pages": rec.get("pages") or {}}
                return {"key": f"{rec.get('operation')}:{label}", "record": record}
        return None

    def chain_after_page(self, row: dict, process: dict, receipt, *, now: float) -> list[str]:
        """The rules authored ``after: rule:ID`` on a PAGE rule, armed on each worker that PAGE started (contract
        §6.2: a rule reference's watch is created when that start is established): the producing arm record (its
        ``arm_key`` on the ``run_page`` row's process, closed watches included) and, for every job U1's receipt shows
        running with its native id, one arm labelled ``rule:ID`` on that worker's return watch — its own arm key per
        job, its starts committed with the worker's session as after-session. A repeat finds its arm and adds nothing;
        a chained start that cannot be committed is one queued line, its rule then an ordinary return."""
        program, rule_id, arm_key = row.get("program"), process.get("rule"), process.get("arm_key")
        if not rule_id or not arm_key:
            return []
        rec = None
        for r in self.store.read("SELECT * FROM sb_watches WHERE rule=?", (RETURN_WATCH_RULE,)):
            w = watches.view(r)
            if _core(w.get("program")) == _core(program) and arm_key in (w.get("return_arms") or {}):
                rec = w["return_arms"][arm_key]
                break
        label = f"rule:{rule_id}"
        if rec is None or not any(_names_target(rule, label) for rule in (rec.get("then") or {}).get("rules") or []):
            return []
        sockets = {j.get("key"): j.get("socket") for j in (process.get("plan") or {}).get("jobs") or []}
        starts = (receipt or {}).get("starts") or {} if isinstance(receipt, dict) else {}
        said = []
        for job, got in sorted(starts.items()):
            if not isinstance(got, dict) or got.get("status") != "running" or not got.get("target"):
                continue
            session, socket = got["target"], sockets.get(job)
            key = f"{rec.get('operation')}:{label}:{job}"
            record = {"schema_version": 1, "operation": rec.get("operation"), "page": rec.get("page"),
                      "input_sha256": rec.get("input_sha256"), "label": label, "arm_key": key,
                      "target": {"kind": "seat", "session": session, "socket": socket, "label": label, "job": None},
                      "then": rec.get("then"), "on_return": rec.get("on_return"), "max_s": rec.get("max_s"),
                      "armed_at": now, "armed_by": f"PAGE {process.get('operation')}", "pages": rec.get("pages") or {}}
            with self.store.write("sb"):
                w = watches.open_row(self.store, target=session, program=program, owner=f"conductor:{program}",
                                     mode="deliver" if self.sb.opted_in(program) else "mirror",
                                     by=record["armed_by"], rule=RETURN_WATCH_RULE, now=now)
                if key in (w.get("return_arms") or {}):
                    continue                          # chained already (a resumed PAGE): nothing added
                fields = {"return_arms": {**(w.get("return_arms") or {}), key: record}}
                if not w.get("return_target") and not w.get("episode"):
                    fields["return_target"] = {"kind": "seat", "session": session, "series": None, "socket": socket,
                                               "job": None, "input_id": None}
                w = watches.update(self.store, w["id"], **fields) or w
            made = {"watch": w["id"], "watches": [w["id"]], "record": record, "program": program}
            try:
                got_then = self._commit_then(made, by=record["armed_by"], now=now, clock=False)
                said.append(f"{key}: armed on {session} ({len(got_then['commitments'])} chained start(s))")
            except Exception as error:  # noqa: BLE001 — the arm stays; a matched rule with no commitment is lane 2
                why = " ".join(str(error).split())[:200]
                did = _queue_note(self.sb, program, f"{key}'s chained start could not be armed on {session}: "
                                                   f"{why}. Its rule reaches you as an ordinary return.", now=now,
                                  key=_line_key("page-chain", key, "unarmed"))
                said.append(f"{key}: its chained start could not be armed ({why}; digest {did})")
        return said

    def _not_started(self, c: dict, state: str, reason: str, text: str, cause: dict, now: float, *,
                     wake: bool = False) -> list[str]:
        """A U2 commitment that did not start: its new state and its line, keyed by the commitment, that state and
        its cause (contract §§6.8, 7). A definite failure, and a suspension by a Manager's or Dan's word since arming
        (``wake``, as the engine's own suspension wakes), tell its Conductor once through ``_tell`` — the qualified
        delivery, its held line for nobody the same keyed line; while the Switchboard is off for the program that same
        line is queued for the Conductor's next message instead. Held, and a suspension because the Switchboard is off,
        stay live with their line queued."""
        commitments.change(self.store, c["id"], state, reason=reason, now=now)
        if state in commitments.ENDED:
            self.sb._release(c, now)
        key = _line_key("commitment", c["id"], state, (cause or {}).get("id"))
        if state == "failed" or wake:
            got = self._tell(c["program"], text, event=(cause or {}).get("id"), rule=f"return:{c['label']}",
                             key=key, now=now)
            if "delivered" in got:
                return [f"{c['label']}: {state} ({reason}); its Conductor {got.get('delivered')} told"]
            if "queued" in got:
                return [f"{c['label']}: {state} ({reason}; digest {got['queued']})"]
            return [f"{c['label']}: {state} ({reason}); its notice held ({got.get('held')}; digest "
                    f"{got.get('digest_id')})"]
        did = _queue_note(self.sb, c["program"], text, now=now, key=key)
        return [f"{c['label']}: {state} ({reason}; digest {did})"]

    def _tell(self, program: str, text: str, *, event, rule: str, key: str, now: float) -> dict:
        """One U2 line its Conductor must act on now — a start that did not start (``_not_started``), a scheduled
        PAGE suspended at its instant (``clock``) — through lane 2's qualified delivery while the Switchboard is live
        for the program (``deliver``: the engine's current address on the pass's indexed view, never a fresh read in
        it nor a bare _resolve wake; once per ``event`` and ``rule``); undelivered, the same line held under ``key`` for
        the next message or the successor. Off, that keyed line is queued for the Conductor's next message and nobody
        is woken. → the delivery's receipt (``delivered``), ``held``/``refused`` with ``digest_id``, or ``queued``."""
        if not self.sb.live(program):            # off: its line waits for the next message instead
            return {"queued": _queue_note(self.sb, program, text, now=now, key=key)}
        got = deliver(self.sb, program, text, event=event, rule=rule, now=now, fresh=False, line_key=key)
        if "delivered" in got:
            return got
        did = got.get("digest_id") or _queue_note(self.sb, program, text, held=True, now=now,
                                                  key=key)   # never a lost notice: the successor's first message
        return {**got, "digest_id": did}

    # -- the message surface (contract §§5.1, 6.7; called from oc.sh switchboard note · return-message ·
    #    return-message-receipt in the caller's own process, never from the keeper's pass)

    # @beacon[
    #   id=engine-sb@return_note,
    #   slice_labels=opc-engine,
    #   kind=ast,
    #   comment=The record-only note (contract YTGG90 §6.7; oc.sh switchboard note): one attributed record AP in the program's record home (Working notes, else its root) under the note's stable invocation key, its conductor_note header and exact text read back, then one with_next Mail note (key=u2:note:CORE:ID, about=note:AP), then frozen through the write-once owner — the live mailbox is checked before any capture, so pre-cutover nothing is recorded. A retry under the same note id adopts the message row and record, or finds the record by its witness — never a second record or line. No native input, steer.arrived or suspension; an incomplete effect is the sender's receipt (exit 3), never a wake.,
    # ]
    def note(self, request: dict, *, by: str, now: float | None = None) -> dict:
        """One record-only note (contract §6.7) → ``{note, digest_id, mail_id, state, home, frozen}`` after both
        publication and the queue receipt are known; ``state`` is ``recorded`` (captured now) or ``adopted`` (an
        earlier attempt under the same note id). Raises ReturnRuleError for a malformed request (nothing written) and
        ReturnEffectError for an incomplete effect (its receipt names the record and line that exist; repeating the
        same note id reconciles them) or a definite refusal. The injected mailbox is checked live BEFORE any Workflowy
        capture or freeze, so a pre-cutover run records and queues nothing; nothing here sends, steers, prompts,
        resumes or asks."""
        import asyncio
        now = time.time() if now is None else now
        note = _note_request(request)
        key = _line_key("note", note["core"], note["id"])
        mail = getattr(self.sb, "mail", None)
        if mail is None:
            raise ReturnEffectError("Switchboard mail is not wired", receipt={"note": None, "digest_id": None},
                                    failed=True)
        mail.require_live()
        if self.store.read("SELECT 1 FROM sqlite_master WHERE type='table' AND name='msg_messages'"):
            rows = self.store.read("SELECT id, body FROM msg_messages WHERE key=?", (key,))
            if rows:                               # recorded, read back and queued before: adopt both, finish freeze
                line = dict(rows[0])
                ap = _note_of_line(line["body"])
                if ap is None:
                    raise ReturnEffectError(f"the queued line {line['id']} names no record; nothing was changed",
                                            receipt={"note": None, "digest_id": line["id"]})
                asyncio.run(_with_note_client(lambda wf: _freeze_note(wf, ap, note, key=key,
                                                                      receipt={"note": ap, "digest_id": line["id"]})))
                return {"note": ap, "digest_id": line["id"], "mail_id": f"M-{line['id']}", "state": "adopted",
                        "home": None, "frozen": True}
        return asyncio.run(_with_note_client(lambda wf: _publish_note(self.sb, wf, note, key=key, by=by, now=now)))

    # @beacon[
    #   id=engine-sb@return_prepare_message,
    #   slice_labels=opc-engine,
    #   kind=ast,
    #   comment=The question boundary's message adapter (contract YTGG90 §§5.3, 6.7; oc.sh switchboard return-message / return-message-receipt): prepare_message records one prepare_message action per attachment id and runs its body (message_action) under the action's claim and once key — W2-C P3 retired the Digest snapshot, so the current Conductor's question is the text unchanged with no ids. A repeat adopts the stored receipt; another request under the same id is an input conflict. take_message reports the snapshot's empty digest_ids as taken 0 on delivered or pending, under the actual native message key. No native send, no second formatter or taken writer.,
    # ]
    def prepare_message(self, request: dict, *, by: str, now: float | None = None) -> dict:
        """``return-message`` (contract §6.7) → ``{attachment_id, message, digest_ids, state}`` (plus ``program``,
        ``session`` and, when nothing was attached, ``why``): the receipt stored on the attachment's one
        ``prepare_message`` action. Nothing is sent and nothing is taken here."""
        req = _message_request(request)
        rule = f"message:{req['attachment_id']}"
        row = self._message_row(rule)
        if row is None:
            made = actions.intend(self.store, "prepare_message", event=None, rule=rule, program=req["program"],
                                  target=req["session"], now=now)
            if made is not None:
                return_actions.annotate(self.store, made["id"], request=req)
            row = self._message_row(rule)
        stored = (row.get("evidence") or {}).get("request") or {}
        if not stored:
            raise ReturnEffectError(f"the attachment {req['attachment_id']} is being recorded by another call; "
                                    "repeat the same request", receipt={"attachment_id": req["attachment_id"],
                                                                        "action": row["id"], "state": row["state"]})
        if (_core(stored.get("program")), stored.get("session"), stored.get("text")) != \
                (_core(req["program"]), req["session"], req["text"]):
            raise ReturnRuleError(f"the attachment {req['attachment_id']} was already prepared for another request; "
                                  "the same attachment id adopts only the same program, session and text.",
                                  code="input_conflict", field="attachment_id")
        if row["state"] == "intended":
            from functools import partial
            return_actions.run(row["id"], store=self.store, now=now,
                               dispatch={"prepare_message": partial(message_action, sb=self.sb)})
            row = self._message_row(rule)
        if row["state"] != "done" or not isinstance(row.get("receipt"), dict):
            raise ReturnEffectError(f"the attachment {req['attachment_id']}'s preparation has not finished "
                                    f"(action {row['id']} is {row['state']}); its own owner settles it, and the same "
                                    "request then reads its receipt",
                                    receipt={"attachment_id": req["attachment_id"], "action": row["id"],
                                             "state": row["state"], "pending": row["key"]})
        return row["receipt"]

    def take_message(self, request: dict, *, by: str, now: float | None = None) -> dict:
        """``return-message-receipt`` (contract §6.7) → ``{attachment_id, taken, newly_taken, state, message_key,
        digest_ids}``: the attachment's prepared ids (empty after W2-C P3 retired the Digest snapshot) with taken 0 under the actual native
        message key, only on ``delivered`` or ``pending``; refused or unknown takes nothing. ``taken`` is how many of
        the snapshot that key holds, so a repeated receipt (a lost acknowledgement) answers the same."""
        if not isinstance(request, dict) or request.get("schema_version") != 1:
            raise ReturnRuleError("The message receipt needs schema_version 1.", code="malformed_rule",
                                  field="schema_version")
        att, state, key = request.get("attachment_id"), request.get("state"), request.get("message_key")
        if not isinstance(att, str) or not att.strip():
            raise ReturnRuleError("The message receipt needs its attachment_id.", code="malformed_rule",
                                  field="attachment_id")
        if not isinstance(state, str) or not state.strip():
            raise ReturnRuleError("The message receipt needs the native outcome's state.", code="malformed_rule",
                                  field="state")
        if state in TAKEN_ON and (not isinstance(key, str) or not key.strip()):
            raise ReturnRuleError(f"A {state} receipt needs the actual native message key.", code="malformed_rule",
                                  field="message_key")
        row = self._message_row(f"message:{att}")
        if row is None:
            raise ReturnRuleError(f"No message was prepared under the attachment {att}.", code="missing_reference",
                                  field="attachment_id")
        receipt = row.get("receipt")
        if row["state"] != "done" or not isinstance(receipt, dict):
            raise ReturnEffectError(f"the attachment {att}'s preparation has not finished (action {row['id']} is "
                                    f"{row['state']}); nothing was taken",
                                    receipt={"attachment_id": att, "action": row["id"], "taken": 0})
        ids = [int(i) for i in receipt.get("digest_ids") or []]
        newly = 0
        taken = 0
        takes = list((row.get("evidence") or {}).get("takes") or [])
        takes.append({"state": state, "message_key": key, "newly_taken": newly,
                      "at": time.time() if now is None else now, "by": by})
        _update_evidence(self.store, row, takes=takes)
        return {"attachment_id": att, "taken": taken, "newly_taken": newly, "state": state, "message_key": key,
                "digest_ids": ids}

    def _message_row(self, rule: str) -> dict | None:
        actions.ensure(self.store)
        rows = self.store.read("SELECT * FROM sb_actions WHERE kind='prepare_message' AND rule=? AND would=0 "
                               "ORDER BY id LIMIT 1", (rule,))
        return return_actions._view(rows[0]) if rows else None

    # -- return-status's projection (read only)

    def status(self, program: str | None = None) -> dict:
        """``return-status`` (contract §5.3): the return watches with their arms, episodes and schedule, U2's actions,
        the pending once keys, the program's queued lines, the observation projection's unpublished values and named
        gaps (§6.12), and ``switch`` — the existing stage-2 switch as it reads for the program (``off``, ``opted_in``,
        ``live`` and ``stage``: 2 when it is opted in and on, else 1; ``stage`` None with no program). The switch alone
        never adopts: U1's ``return_loop_enabled`` also needs the program's own ``return_loop: adopted``.
        Program filtering applies to actions and pending keys before their display windows, as it does to watches."""
        core = _core(program)
        live = bool(program) and self.sb.live(program)
        switch = {**self.sb.switch(program), "live": live, "stage": (2 if live else 1) if program else None}
        rows = [w for w in watches.live(self.store)
                if w.get("rule") == RETURN_WATCH_RULE and (not core or _core(w.get("program")) == core)]
        scope = " AND UPPER(program) IN (?, ?)" if core else ""
        params = (core, f"[AP:{core}]") if core else ()
        acts = [{k: r[k] for k in ("id", "kind", "event", "commitment", "rule", "program", "target", "key", "state",
                                   "would", "intended_at", "done_at")}
                for r in self.store.read("SELECT * FROM sb_actions WHERE kind IN "
                                         "('route_return','run_page','run_return_start','prepare_message',"
                                         "'fork_return')" + scope + " ORDER BY id DESC LIMIT 50", params)]
        scope = " AND UPPER(a.program) IN (?, ?)" if core else ""
        pending = [dict(r) for r in self.store.read(
            "SELECT e.key, e.intent_at FROM engine_once e LEFT JOIN sb_actions a ON a.key=e.key "
            "WHERE e.outcome IS NULL AND e.key LIKE 'sb:%'" + scope + " ORDER BY e.intent_at LIMIT 50", params)]
        return {"watches": rows, "actions": acts, "pending": pending, "digest": self.sb._queued_notes(self.store, program),
                "due": due_items(self.store, program, time.time()),
                "observations": self._observation_status(core), "switch": switch}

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
        target's typed state is read here through Room's relay projection over the pass's own store (never
        ``relay wait`` in the keeper): an active check or repair is running
        work, not a return; only its exposed stop or finished series is the external return; a dead owner's recovery
        routes to its Conductor, never ``relay start`` again. Held notices rest while the switch is off or the
        indexed current recipient is unavailable, instead of respawning a child on every pass."""
        said = []
        for w in watches.live(self.store):
            if w.get("rule") != RETURN_WATCH_RULE or watches.on_duty(w) or w.get("mode") != "deliver":
                continue
            episodes = _episode_records(w)
            for episode in episodes.values():
                if episode.get("hold") and episode.get("state") != "owned":
                    if self.sb.live(w.get("program")):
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
        """Dispatch the original route when a held notice has a live switch and qualified indexed recipient."""
        episode = w.get("episode") or {}
        row = return_actions._row(self.store, episode.get("route_action") or 0, by_id=True)
        if row is None:
            rows = self.store.read("SELECT * FROM sb_actions WHERE kind='route_return' AND event IS ? AND rule=?",
                                   (episode.get("event"), f"watch:{w['id']}"))
            row = return_actions._view(rows[0]) if rows else None
        if row is None:
            return []
        if episode.get("hold"):
            if not self.sb.live(w.get("program")):
                return []
            try:
                current, _ = acting_conductor(self.sb.meta.program(w.get("program"), fresh=False))
            except Exception:  # noqa: BLE001 — an unreadable recipient is still held, never a reason to respawn
                current = None
            if current is None:
                return []
            if ((row.get("evidence") or {}).get("continuation") or {}).get("owner") == "recipient":
                _update_evidence(self.store, row, continuation={"owner": "child"})
        return_actions.intend_once(self.store, row)
        return [return_actions.settle(self.store, row["key"], now=now, alive=self.sb.world.get("alive"),
                                      spawner=self.sb.world.get("spawn_action"))]

    # @beacon[
    #   id=engine-sb@return_relay,
    #   slice_labels=opc-engine,opc-relay-series,
    #   kind=ast,
    #   comment=One relay target's typed observation (contracts YTGG90 §6.11, MBG56M §4.3): the series state arrives from Room's relay_status over the pass's own Store (an injected series_state seam keeps its one-argument interface), never a series JSON file; a terminal (outcome, ended) routes once, running, checking or repair work decides nothing, and a dead owner's recovery routes once per stop generation to its Conductor, never a relay start.,
    # ]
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
            seam = world.get("series_state")
            state = seam(series) if seam else _series_state(series, store=self.store)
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
            with self.store.write(("sb", "msg")) as tx:  # the keyed line and its told-once mark commit together
                did = _queue_note(self.sb, program, f"{series}'s owner is gone with no outcome; its recovery is "
                                                    f"with its Conductor (the relay is not started again).",
                                  now=now, key=_line_key("relay-recovery", w["id"], generation), tx=tx)
                watches.update(self.store, w["id"], mark={**mark, "relay_recovery": generation,
                                                          "relay_recovery_digest": did})
            return [f"{program}: {series}: its dead owner's recovery routed to its Conductor (digest {did})"]
        return []                                       # running work, a check or a repair among them: not a return

    def clock(self, rule, program: str, fired: int, now: float, world: dict) -> list[str]:
        """``return_clock``'s own timer case (contract §6.8): each due stored item fires once through its own child,
        keyed by the scheduled key — a restart, missed passes, off/on and a Manager's suspension preserve one
        scheduled key, and every due item leaves ``waiting`` exactly once, in the pass that handles it, by a merge
        against committed custody. A page item intends its ``run_page`` child with its stored plan in the process
        evidence (the child executes the whole U1 operation, its per-job rows under the row's own tag); a start item
        fires through its stored commitment's own checks (an admission, cap or P9 failure reaches lane 2 with the
        failed check and receipt); an item that cannot run sends one lane-2 notice from the pass, exactly once —
        never a silent failed close and never the old queued line alone. A Manager's word since arming suspends the
        item here, at its firing, never by hiding it (W5), and wakes its Conductor once, as the engine's own
        suspension does (contract §7; ``_tell``, its line queued instead while off): a start through its commitment's
        own checks (suspended, the engine's ``confirm N`` / ``cancel N`` line; ``confirm`` fires it once under the same
        key), a PAGE by the same suspending-steer reading (suspended, its line naming the page to step). The item's
        state says what became of it: fired, suspended, held or failed. No due item means no action child."""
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
                if self._mark_scheduled(item, "fired", now=now):    # exactly once; then what its checks decided
                    self._reflect_scheduled(item, c, now=now)
                continue
            if kind == "page":
                if not action.get("page"):
                    self._scheduling_failed(item, "page", key, rule_id, at_text,
                                            "its stored plan names no page", fired=fired, now=now)
                    continue
                steer = checks.no_manager_steer_since(checks.Ctx(
                    self.store, self.meta, now, None, {"program": item.get("program"), "state": "waiting",
                                                       "made_at": float(item.get("armed_at") or 0)}, program, world))
                if not steer.ok:                  # a Manager's word since arming: suspended visibly, never hidden,
                    if self._mark_scheduled(item, "suspended", now=now, why=steer.found):   # its Conductor woken once
                        got = self._tell(program, (
                            f"{program}'s scheduled PAGE {action.get('page')} (rule {rule_id}, due {at_text}) is "
                            f"suspended: a Manager's word reached the program ({steer.found}). Nothing was started; "
                            f"to run it, step the page (oc.sh step \"{action.get('page')}\")."),
                            event=fired, rule=f"return:clock:{key}:suspended",
                            key=_line_key("clock", _core(program), key, "suspended"), now=now)
                        said.append(f"{program}: scheduled item {key} suspended ("
                                    + (f"its Conductor {got['delivered']} told" if "delivered" in got else
                                       f"digest {got.get('queued') or got.get('digest_id')}") + ")")
                    continue
                row = actions.intend(self.store, "run_page", event=None, rule=f"clock:{key}", program=program,
                                     target=str(item.get("target") or ""), now=now)
                self._mark_scheduled(item, "fired", now=now)    # exactly once, even when its child owns the key
                if row is None:
                    continue                                    # its child or the settler owns the key already
                row = return_actions.annotate(self.store, row["id"],
                                              process={"intent": "spawn", "scheduled": key,
                                                       "page": action.get("page"), "operation": item.get("operation"),
                                                       "rule": rule_id, "plan": item.get("plan"),
                                                       "arm_key": item.get("arm_key")})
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

    def _mark_scheduled(self, item: dict, state: str, *, now: float | None = None,
                        from_states: tuple = ("waiting",), **extra) -> bool:
        """One scheduled item leaves ``waiting`` exactly once (contract §6.8; Leg 9 custody): the merge rereads the
        committed watch row inside the short sb transaction and changes only that item's key — a fired or failed
        item is never touched again. ``from_states`` (a confirmed suspended or held start, a firing's reflected
        outcome) names the other states it may leave. A clock holder (a page that started no worker) whose items
        have all left ``waiting`` closes: it holds custody of nothing more."""
        now = time.time() if now is None else now
        with self.store.write("sb"):
            scheduled = self._scheduled(item["watch"])
            current = (scheduled or {}).get(item["key"])
            if not scheduled or current is None or current.get("state") not in from_states:
                return False              # another pass handled it: never reset a fired or failed item
            mark = {**current, "state": state}
            if state == "fired":
                mark["fired_at"] = now
            mark.update(extra)
            scheduled[item["key"]] = mark
            w = watches.update(self.store, item["watch"], scheduled=scheduled) or {}
            if (w.get("return_target") or {}).get("kind") == "clock" and w.get("state") != "closed" \
                    and not any(i.get("state") == "waiting" for i in scheduled.values()):
                watches.close_row(self.store, item["watch"], now=now)
            return True

    def _reflect_scheduled(self, item: dict, c: dict, *, now: float) -> None:
        """A fired scheduled start's item says what its commitment's checks decided: suspended, held or failed when
        they did not dispatch the start (``confirm`` and ``resume`` then fire it once under the same key); a
        dispatched start stays fired."""
        state = (commitments.get(self.store, c["id"]) or {}).get("state")
        if state in ("suspended", "held", "failed"):
            self._mark_scheduled(item, state, now=now, from_states=("fired",),
                                 why=(commitments.get(self.store, c["id"]) or {}).get("reason"))

    def _scheduling_failed(self, item: dict, kind: str, key: str, rule_id, at_text: str, check: str, *, fired,
                           now: float | None = None) -> None:
        """A due scheduled item that cannot run (contract §6.8): one lane-2 notice from the pass with the exact
        failure and receipt — the engine's indexed view, never a fresh read in it; undelivered, one held line keyed by
        the scheduled key (the delivery's own held line and this fallback are that one line) for the successor, its
        id on the item. The item is marked failed, so later passes add no notice, line or child for that key."""
        now = time.time() if now is None else now
        program = item.get("program")
        text = (f"{program}'s scheduled {kind} {key} (rule {rule_id}, due {at_text}) could not run: {check}. "
                "Nothing was started.")
        line_key = _line_key("clock", _core(program), key, "cannot-run")
        got = deliver(self.sb, program, text, event=fired, rule=f"return:clock:{key}", now=now, fresh=False,
                      line_key=line_key)
        did = None
        if "delivered" not in got:              # never a lost notice: the successor's first message carries it
            did = got.get("digest_id") or _queue_note(self.sb, program, text, held=True, now=now, key=line_key)
        self._mark_scheduled(item, "failed", now=now, why=check, notice=got,
                             **({"digest_id": did} if did is not None else {}))

    def _scheduled(self, watch_id: int) -> dict | None:
        rows = self.store.read("SELECT body FROM sb_watches WHERE id=?", (watch_id,))
        return (json.loads(rows[0]["body"]) if rows and rows[0]["body"] else {}).get("scheduled")


# --------------------------------------------------------------------------- lane 2's delivery

# @beacon[
#   id=engine-sb@return_deliver,
#   slice_labels=opc-engine,opc-addressing,
#   kind=ast,
#   comment=Lane 2's delivery (contract YTGG90 §6.7): persist the original notice event, rule, key and authored text before registry, held or direct delivery. Recovery uses that same identity and the existing wake and Door owners. A no-hook child persists the exact prepared mapping before _wake(prepared=); W2-C P3 retired the Digest snapshot so the mapping carries the notice text and no ids. Refusal alone may use again; unknown is never resent. The exact held Mail row's delivered state finishes the same authored notice without another wake. Keeper-built boards retain their existing prepared path. Nobody home: one pending Mail note keyed by the notice's wake identity (or the caller's line_key, the same key its own fallback uses), its id in the held receipt (§6.8).,
# ]
def deliver(sb, program: str, text: str, *, watch_id: int | None = None, event=None, rule=None, now=None,
            again: bool = False, fresh: bool = True, owner_row: dict | None = None,
            line_key: str | None = None) -> dict:
    """One lane-2 notice to the program's current Conductor, resolved here by the qualified rule. ``fresh`` (the
    route child's send) re-reads Meta now; the pass's own notices resolve on the engine's latest indexed view — the
    same qualified rule, never a Workflowy read inside the pass. Only delivered/pending receipts return
    ``delivered``; refused or failed/unproved wakes return their exact evidence, never optimistic success.
    A no-hook child's ``owner_row`` retains the exact prepared mapping with the original wake key.
    Keeper-built boards omit that prepared path. The original notice identity and text are durable before any
    registry lookup or hold, so a matched-rule wake never recovers under a generic boundary's rule or text.
    Held for nobody, the notice is one keyed pending Mail note (``line_key``, else its wake identity): a caller holding
    the same notice itself passes the same key, so the two are one line; the held receipt carries ``digest_id``."""
    notice = _record_notice(sb, owner_row, watch_id, text, event=event, rule=rule)
    event, rule, text = notice["event"], notice["rule"], notice["text"]
    held = _held_notice(sb, owner_row, program, event=event, rule=rule)
    if held and held.get("taken_key"):
        return {"delivered": f"conductor:{program}",
                "digest_receipt": {"digest_id": held["id"], "key": held["taken_key"],
                                   "basis": "Mail's delivered note receipt; native session not re-derived"}}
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
    line_key = line_key or _notice_key(event, rule)
    if owner_row is None:
        did = _queue_note(sb, program, text, held=True, now=now, key=line_key)
    elif held is None:
        # _queue_note and the local owner's exact row-id link share the existing short sb transaction.
        # No native or Workflowy read runs here, and neither formatting nor taken semantics has a second writer.
        with sb.store.write(("sb", "msg")) as tx:
            fresh = return_actions._row(sb.store, owner_row["id"], by_id=True) or owner_row
            held_notices = dict((fresh.get("evidence") or {}).get("held_notices") or {})
            key = actions.key_of("wake", event, rule=rule)
            if key not in held_notices:
                held_notices[key] = _queue_note(sb, program, text, held=True, now=now, key=line_key, tx=tx)
                _update_evidence(sb.store, owner_row, held_notices=held_notices)
            did = held_notices[key]
    else:
        did = held["id"]
    return {"held": "nobody", "why": why, "digest_id": did}


def _held_notice(sb, row, program, *, event, rule):
    """The exact held row this notice queued, including a later receipt by the existing Mail owner."""
    if row is None:
        return None
    fresh = return_actions._row(sb.store, row["id"], by_id=True) or row
    original = (fresh.get("evidence") or {}).get("return_notice") or {}
    event, rule = original.get("event", event), original.get("rule", rule)
    key = actions.key_of("wake", event, rule=rule)
    rid = ((fresh.get("evidence") or {}).get("held_notices") or {}).get(key)
    if rid is None:
        return None
    if sb.store.read("SELECT 1 FROM sqlite_master WHERE type='table' AND name='msg_messages'"):
        rows = sb.store.read("SELECT id, state, delivered_at FROM msg_messages WHERE id=?", (rid,))
        if rows:
            line = dict(rows[0])
            if line.get("state") == "delivered":
                return {"id": line["id"], "taken_key": f"M-{line['id']}", "taken_at": line.get("delivered_at")}
            return {"id": line["id"], "taken_key": None, "taken_at": None}
    return None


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
    — the receipt's session and its message id, never an action id or a once key — and handled_at at that receipt.
    A refused or unknown wake merges nothing."""
    wake = wake or {}
    got = receipt or wake.get("receipt") or {}
    handled_at = wake.get("done_at")
    updates = {}
    if got.get("session") and got.get("message_id"):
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
#   comment=Persist one return's authored notice identity before either held or direct delivery (contract YTGG90 §6.7): its original event, wake rule, key and exact text stay on the owning action and episode. Same-key recovery reuses the record. Optional preparation is the notice text with no digest ids (W2-C P3 retired the Digest snapshot) outside this short Store transaction; the Door remains the native receipt owner.,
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
    """Prepare outside the custody transaction, then persist and reuse the notice's text with no digest ids."""
    if owner_row is None and watch_id is not None:
        rows = sb.store.read("SELECT * FROM sb_watches WHERE id=?", (watch_id,))
        w = watches.view(rows[0]) if rows else {}
        rid = (w.get("episode") or {}).get("route_action")
        owner_row = return_actions._row(sb.store, rid, by_id=True) if rid else None
    if owner_row is None:
        return None
    notice = _record_notice(sb, owner_row, watch_id, text, event=event, rule=rule)
    if "prepared" not in notice:
        prepared = {"message": notice["text"], "digest_ids": []}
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
    """An unaccepted notice rests with its recipient condition; only the original route resumes when it clears."""
    why = delivery.get("why") or f"its notice is {delivery.get('held') or delivery.get('refused') or 'unproved'}"
    _save_episode(store, w["id"], {"route_action": episode.get("route_action"), "state": "waking",
                                   "delivery": delivery, "hold": {"kind": "delivery", "why": why, "at": now}})
    return _pending(store, row, {"delivery": delivery, "why": why}, owner="recipient")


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
#   slice_labels=opc-engine,opc-seat-lifecycle,opc-host-callers,
#   kind=ast,
#   comment=Gather lifecycle, note and gate evidence in the detached return-routing child, not on every empty keeper pass. Read the shared turn adapter and preserve raw phase, ownership and delivery attention while projecting the canonical ended/live/unknown class from session_card.assess (_snapshot's return_phase) or seat_turn.ended_class; the native messages are the awaited episode's own final assistant reply on every backend (_final_messages). Retain the backend's input, generation or cursor witness for exact completion identity; a current native snapshot alone does not prove the awaited input completed.,
# ]
def _snapshot(sb, w: dict, *, now: float) -> dict:
    """The awaited episode's fixed evidence, gathered here in the child (contract §6.11): the native turn end of the
    exact awaited input with its own final assistant reply (``_final_messages``), the current output note, and its
    gate records — absence stays unavailable, never an empty
    success. The claim's own completion witness rides in ``identity`` (the stable return id is read from U1's
    existing owners against it, never re-derived): Claude's ``record.last_input_uuid`` and ``result.cursor``,
    Antigravity's ``record.last_input_uuid``, ``generation`` and ``last_rpc_cursor``, an OpenCode closing idle
    marker's id with the newest user message before it; a relay retains the terminal series, outcome and
    ended witness already claimed by its observer. The extraction keys stay P2's."""
    session = ((w.get("return_target") or {}).get("session")) or w.get("target")
    turn = _turn_end(str(session)) if session and not str(session).startswith("[ap:") else None
    native = {"phase": "unobserved", "messages": [], "input_id": None}
    identity = None
    if turn is not None:
        evidence = getattr(turn, "evidence", None) or {}
        import seat_turn
        assessment = evidence.get("assessment")
        ended = ((seat_turn.return_phase(assessment) if isinstance(assessment, dict) else None)
                 or seat_turn.ended_class(turn.phase) or "unknown")
        native = {"phase": ended, "raw_phase": turn.phase, "owner": getattr(turn, "owner", None),
                  "delivery_attention": bool(getattr(turn, "delivery_attention", False)),
                  "error": turn.error, "reasons": list(turn.reasons),
                  "messages": _final_messages(turn, str(session)), "input_id": _input_id(turn)}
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


# @beacon[
#   id=engine-sb@return_final_messages,
#   slice_labels=opc-engine,opc-seat-lifecycle,
#   kind=ast,
#   comment=The one reader of a returned turn's final assistant reply, used by the return router's native_last_line and the fork lane's CONDUCTOR PAGE line (contract YTGG90 §6.1; U3 1AJIEE §6.4): Claude the turn's own user-origin result text (result.result; a doorbell turn's through _wake_result); OpenCode the assistant text items after the newest user input before the closing idle marker, never a user, synthetic or system prompt; Antigravity the host's committed turn_reply for the awaited input, its recorded last words only when that owner cannot be consulted. Oldest first; nothing readable is an empty list, never the prompt.,
# ]
def _final_messages(turn, session: str | None = None) -> list[str]:
    """The awaited episode's own final assistant reply as text, oldest first, on every backend (contract §6.1):
    Claude's result text, OpenCode's assistant text after the awaited input, Antigravity's committed reply. A prompt,
    a placeholder or another turn is never it; nothing readable is an empty list."""
    evidence = getattr(turn, "evidence", None) or {}
    record = evidence.get("record") if isinstance(evidence.get("record"), dict) else {}
    backend = _reply_backend(session, evidence, record)
    if backend == "claude":
        result = evidence.get("result") if isinstance(evidence.get("result"), dict) else {}
        text = result.get("result")
        return [text] if isinstance(text, str) and text.strip() else []
    if backend == "antigravity":
        return _agy_reply(record, session)
    return _opencode_reply(evidence)


def _reply_backend(session, evidence: dict, record: dict) -> str:
    """The backend whose reply shape this turn carries: its session id when known, else its evidence's own shape."""
    from engine.meta import rules as meta_rules
    if session:
        return meta_rules.backend_of(str(session))
    if "messages" in evidence or "idle" in evidence:
        return "opencode"
    if record.get("execution_id"):
        return meta_rules.backend_of(str(record["execution_id"]))
    return "claude" if "result" in evidence else "opencode"


def _opencode_reply(evidence: dict) -> list[str]:
    """OpenCode's reply: the text items of the assistant messages after the newest user input before the closing idle
    marker (``oc_client.msg_text``), never that input or any user, synthetic or system message."""
    from oc_client import msg_text, msg_type
    messages = [m for m in evidence.get("messages") or [] if isinstance(m, dict)]
    idle = evidence.get("idle") if isinstance(evidence.get("idle"), dict) else {}
    marker = next((i for i, m in enumerate(messages) if idle.get("id") and m.get("id") == idle.get("id")),
                  len(messages))
    start = max((i for i, m in enumerate(messages[:marker]) if msg_type(m) == "user"), default=None)
    if start is None:
        return []                                    # no awaited input to tie a reply to
    out = []
    for m in messages[start + 1:marker]:
        if msg_type(m) != "assistant":
            continue
        try:
            text = msg_text(m)
        except Exception:  # noqa: BLE001 — an unreadable item is no reply text
            text = ""
        if isinstance(text, str) and text.strip():
            out.append(text)
    return out


def _agy_reply(record: dict, session) -> list[str]:
    """Antigravity's reply: the host's committed ``turn_reply`` for the awaited input (its steps' texts, the final
    step last); a reply that is not that input's, or not completed, is none. Only when that owner cannot be consulted
    (no host, no turn_reply operation) is the record's ``last_words`` read."""
    eid, mid = record.get("execution_id") or session, record.get("last_input_uuid")
    if eid and mid:
        try:
            import oc_agy
            host = oc_agy.connect(wait=False)
            reply = oc_agy.turn_reply(host, str(eid), str(mid)) if oc_agy.supports_operation(host, "turn_reply") \
                else _NO_OWNER
        except Exception:  # noqa: BLE001 — the owner could not be consulted
            reply = _NO_OWNER
        if reply is not _NO_OWNER:
            if not isinstance(reply, dict) or not reply.get("completed") or reply.get("message_uuid") not in (None, mid):
                return []
            texts = ["\n".join(t for t in (step.get("texts") or []) if isinstance(t, str) and t)
                     for step in reply.get("steps") or [] if isinstance(step, dict)]
            texts = [t for t in texts if t.strip()]
            final = reply.get("text")
            return texts or ([final] if isinstance(final, str) and final.strip() else [])
    last = record.get("last_words")
    return [last] if isinstance(last, str) and last.strip() else []


_NO_OWNER = object()      # the Antigravity reply owner could not be consulted (distinct from "it holds no reply")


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
    observed = witness.get("input") if witness.get("backend") in ("claude", "antigravity") \
        else witness.get("last_user")
    return not expected or expected == observed


def _completion_witness(snapshot: dict):
    """A native completion witness is available only when its backend actually named the completion: Claude its input
    and result cursor, Antigravity its input, generation and RPC cursor, OpenCode its closing idle marker."""
    identity = snapshot.get("identity") or {}
    if identity.get("kind") == "relay":
        return identity if identity.get("series") and identity.get("outcome") and identity.get("ended") else None
    native = snapshot.get("native") or {}
    import seat_turn
    if seat_turn.ended_class(native.get("raw_phase") or native.get("phase")) != "ended":
        return None
    if identity.get("backend") == "claude":
        return identity if identity.get("input") and identity.get("cursor") else None
    if identity.get("backend") == "antigravity":
        return identity if identity.get("input") and identity.get("generation") is not None \
            and identity.get("cursor") is not None else None
    return identity if identity.get("idle") else None


# @beacon[
#   id=engine-sb@return_identity,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=The completion episode's stable return id (contract YTGG90 §6.10): consume U1's unchanged id against the already durable native witness and authored input — Claude by input and result cursor, Antigravity by input, host generation and RPC cursor, OpenCode by its idle marker — keeping the evidence owner's own returned-at clock beside the id for the §6.12 projection; relay evidence uses its terminal basis and U1's normalized ended clock. Replay keeps the original witness, id and clock; newest-turn mismatches remain qualified and cannot support owned.,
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
        if witness.get("backend") in ("claude", "antigravity"):
            same = claimed.get("completion_input_id") is not None \
                and claimed.get("completion_input_id") == witness.get("input") \
                and claimed.get("completion_cursor") == witness.get("cursor")
            if witness.get("backend") == "antigravity":    # its host generation names the native conversation too
                same = same and claimed.get("completion_generation") == witness.get("generation")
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
#   comment=The detached return router (contract YTGG90 §§6.1, 6.10, 6.12): persist the claimed witness and original clock before U1's unchanged identity lookup — keeping the evidence owner's clock beside the id, or a named coverage gap when there is none — compare a newly armed candidate without erasing the prior owner, then run, for the returning target only, the rules whose after names it (first authored match wins; an attention or failed end matches none) or the current-policy boundary with the no-match reason, storing each episode's projection value with its transition and publishing through the one repair entry. The matched action runs in _matched, everything else in _boundary: a matched start is the only way a return_start commitment fires, and while the Switchboard is off nothing is started or woken. Recovery uses the same snapshot, route and notice key; a durable provider owner suppresses U2's default wake.,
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
    unclean = _unclean_end(snapshot)
    matched, ledger, first_outcome, named, unavailable = None, [], None, 0, []
    for label in sorted(arms):
        arm = arms[label]
        for rule in arm.get("then", {}).get("rules") or []:
            if not _names_target(rule, arm.get("label") or label, arm):
                continue                   # a rule acts only on its own target's return (job:, wait:, rule:)
            named += 1
            if not _awaited_input(w, snapshot):
                continue
            source = (rule.get("when") or {}).get("source")
            if unclean:                    # a crash or error end satisfies no rule, whatever its last line says
                outcome = {"available": False, "source": source, "reason": unclean}
            else:
                try:
                    outcome = extract_outcome(snapshot, rule["when"])
                except ReturnRuleError as error:
                    outcome = {"available": False, "source": source, "reason": str(error)}
            if outcome.get("available"):
                got = match_rule([rule], outcome)
                if got:
                    ledger.append(got["rule"]["id"])
                    if matched is None:
                        matched = (label, arm, got)
                        first_outcome = outcome
                elif first_outcome is None:
                    first_outcome = outcome
            else:
                unavailable.append(outcome.get("reason"))
    snapshot["outcome"] = first_outcome or {
        "available": False, "source": "native_last_line",
        "reason": (unavailable[0] if unavailable else "no armed source could be read for this episode; the boundary "
                                                      "names it") if named else "no authored rule names this target"}
    _save_episode(store, w["id"], {"route_action": episode.get("route_action"), "snapshot": snapshot})
    w = _route_watch(store, watches.view(store.read("SELECT * FROM sb_watches WHERE id=?", (w["id"],))[0]), row)
    if matched is None:
        no_match = None
        if named:                          # lane 2 names why no authored rule for this target ran
            seen = first_outcome or {}
            no_match = "no rule matched: " + (
                f"{seen.get('source')} is {seen.get('value')!r}" if "value" in seen else
                f"{seen.get('source')} gave {seen.get('fields')!r}" if seen else
                unavailable[0] if unavailable else "the returned turn is not the awaited input")
        said = _boundary(sb, store, row, act, w, episode, snapshot, now=now, why=no_match)
    else:
        label, arm, got = matched
        got = {**got, "matched_ids": ledger}
        said = _matched(sb, store, row, act, w, episode, label, arm, got, now=now)
    publish_observations(store, w.get("program"))
    _warm(sb, w.get("program"), now=now)           # §6.9: a closed watch's claim released, a successor's retained
    return said


# @beacon[
#   id=engine-sb@return_matched,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=Lane 1 (contract YTGG90 §6.2): the first matched rule's exact action, nothing chosen. none queues the factual line (handled by script) and finishes the watch; rearm keeps the watch open, no paid re-arm; wake is lane 2's deliver with the outcome-first notice; page fires its run_page child under the target page's plan stored at arming; start fires its armed commitment through fire_start and settles the source watch, recorded as the script's only when the start was dispatched. While the Switchboard is off a page or wake runs nothing (_switched_off, its line queued); a page that cannot be planned, an unarmed commitment or a kind with no dispatch goes to the boundary with its reason.,
# ]
def _matched(sb, store: Store, row: dict, act, w: dict, episode: dict, label: str, arm: dict, got: dict,
             *, now=None) -> str:
    """The matched rule's exact action (contract §6.2): none records and queues; rearm retains the open row; wake is
    lane 2; page and start fire their own child under the armed identity. While the Switchboard is off for the
    program, a page or wake runs nothing and its line waits for the Conductor's next message, and a start's commitment
    is suspended by its own checks (confirm or cancel), never started; live, a start its checks suspend for a
    Manager's or Dan's word wakes the Conductor once (``fire_start``). A matched start settles its source watch."""
    now = time.time() if now is None else now
    rule_id = got["rule"]["id"]
    action = got["rule"]["action"]
    kind = action["kind"]
    value = ((episode.get("snapshot") or {}).get("outcome") or {}).get("value")
    line = (f"{w.get('target')} returned: rule {rule_id} matched ({got['source']} = {value!r}); "
            f"{len(got.get('matched_ids') or [])} rule(s) matched, first chosen")
    _save_episode(store, w["id"], {"route_action": episode.get("route_action"),   # the ledger: the chosen rule and
                                   "matched_ids": list(got.get("matched_ids") or [])})   # every other that matched
    if kind in ("wake", "page") and not sb.live(w.get("program")):
        return _switched_off(sb, store, row, act, w, episode, "wake" if kind == "wake" else "run_page",
                             f"{line}; its {'PAGE ' + str(action.get('page')) if kind == 'page' else 'wake'} "
                             "was not run.", now=now)
    if kind == "rearm":
        _save_episode(store, w["id"], {"route_action": episode.get("route_action"),
                                       "state": "rearmed", "handled_at": now})
        _close(store, row, act, "done", {"rule": rule_id, "action": kind}, now=now)
        return f"{label}:{rule_id}: still running; its watch is retained, no paid re-arm"
    if kind == "none":
        _save_episode(store, w["id"], {"route_action": episode.get("route_action"),
                                       **_observe_patch(w, episode, "script", handled_at=now, now=now)})
        # the completed rule's line, keyed by this route and rule (contract §6.8), queued before the episode is
        # handled: a replay after a lost reply adopts it, and the close receipt keeps its id
        did = _queue_note(sb, w.get("program"), line, now=now, key=_line_key("route", row["id"], "rule", rule_id))
        _finish_delivery(store, w, episode, now=now, handled_at=now)
        _close(store, row, act, "done", {"rule": rule_id, "action": kind, "digest_id": did}, now=now)
        return f"{label}:{rule_id}: recorded and queued (digest {did}), no gate and no new decision"
    if kind == "wake":
        _save_episode(store, w["id"], {"route_action": episode.get("route_action"), "state": "waking",
                                       "handled_at": now,
                                       **_observe_patch(w, episode, "Conductor", now=now)})
        text = _notice_text(sb, store, w, episode, episode.get("snapshot") or {}, rule_id=rule_id,
                            outcome=f"rule {rule_id} matched ({got['source']} = {value!r}): wake; "
                                    f"{len(got.get('matched_ids') or [])} rule(s) matched, first chosen")
        got_delivery = deliver(sb, w.get("program"), text, watch_id=w["id"], event=row.get("event"),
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
        # the target page's own identity, planned at arming (or here, when that read failed): its run_page row,
        # per-job rows and P9 labels come from its operation and jobs, never the arming page's (W4)
        plan = dict((arm.get("pages") or {}).get(rule_id) or {})
        if not plan.get("operation"):
            plan = _plan_page(sb, action.get("page"))
        if not plan.get("operation"):
            return _boundary(sb, store, row, act, w, episode, (episode.get("snapshot") or {}), now=now,
                             why=f"its PAGE {action.get('page')} could not be planned ({plan.get('unplanned')})")
        return _fire_action(sb, store, row, act, w, episode, "run_page", f"page:{plan['operation']}",
                            {"page": action.get("page"), "operation": plan["operation"], "plan": plan,
                             "rule": rule_id, "arm_key": label, "arming_operation": arm.get("operation")},
                            line, now=now)
    if kind == "start":
        cid = ((arm.get("commitments") or {}).get(rule_id))
        c = commitments.get(store, cid) if cid else None
        if c is None or c.get("state") != "armed":
            return _boundary(sb, store, row, act, w, episode, (episode.get("snapshot") or {}), now=now,
                             why=f"its start's commitment is not armed ({cid})")
        # the match is durable before the firing: a commitment its checks suspend may be confirmed and fire again
        _save_episode(store, w["id"], {"route_action": episode.get("route_action"), "rule": rule_id,
                                       "awaits": {"commitment": c["id"]}})
        sb_returns = sb.returns if getattr(sb, "returns", None) is not None else ReturnLanes(sb)
        said = sb_returns.fire_start(c, {"id": row.get("event"), "kind": "route_return", "session": None},
                                     {"id": row.get("event")}, now, sb.world)
        # handled by script only when its start was dispatched: a start its checks suspended (confirm or cancel) or
        # failed is the Conductor's to handle, and is recorded so (contract §6.12)
        decided = (commitments.get(store, c["id"]) or {}).get("state")
        _save_episode(store, w["id"], {"route_action": episode.get("route_action"),
                                       **_observe_patch(w, episode, "Conductor" if decided in ("suspended", "held",
                                                                                               "failed") else "script",
                                                        now=now)})
        _finish_delivery(store, w, episode, now=now, state="fired", handled_at=now)   # its source watch settled
        _close(store, row, act, "done", {"rule": rule_id, "action": kind}, now=now)
        return f"{label}:{rule_id}: its armed start dispatched ({'; '.join(said)})"
    return _boundary(sb, store, row, act, w, episode, (episode.get("snapshot") or {}), now=now,
                     why=f"the matched action kind {kind!r} has no dispatch")


def _fire_action(sb, store: Store, row: dict, act, w: dict, episode: dict, kind: str, rule_tag: str,
                 process: dict, line: str, *, now=None) -> str:
    """One matched PAGE (or start) action: its child's intent under its own key, the spawn, the episode marked, and
    its line keyed by this route and kind (contract §6.8), queued before the episode is marked fired."""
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
    did = _queue_note(sb, w.get("program"), line, now=now, key=_line_key("route", row["id"], "fired", kind))
    _finish_delivery(store, w, episode, now=now, state="fired", handled_at=now)
    _close(store, row, act, "done", {"fired": kind, "action_row": fresh["id"] if fresh else None,
                                     "digest_id": did}, now=now)
    return f"{kind} dispatched under {rule_tag} (action {fresh['id'] if fresh else '?'}; digest {did})"


def _switched_off(sb, store: Store, row: dict, act, w: dict, episode: dict, kind: str, text: str, *, now=None) -> str:
    """The return path while the Switchboard is off for the program (contract §2 inv. 11, §7, §10.1), the way the
    engine's doorbell holds a landing: nothing is started or woken; what it would have done is recorded, the return's
    factual line is queued for the Conductor's next message (keyed by this route), and the episode is handled there —
    switching on replays nothing. Armed commitments and scheduled items stay as they are."""
    now = time.time() if now is None else now
    program = w.get("program")
    did = _queue_note(sb, program, f"{text} The Switchboard is off: nothing was started or woken.", now=now,
                      key=_line_key("route", row["id"], "off", kind))
    actions.would(store, kind, event=row.get("event"), rule=f"off:{row.get('rule')}", program=program,
                  target=f"conductor:{program}", why="switched off", now=now)
    _save_episode(store, w["id"], {"route_action": episode.get("route_action"), "switched_off": True,
                                   **_observe_patch(w, episode, "Conductor", now=now)})
    _finish_delivery(store, w, episode, now=now)
    _close(store, row, act, "done", {"switched_off": kind, "digest_id": did}, now=now)
    return f"switched off: no {kind}; the return's line is queued for its Conductor's next message (digest {did})"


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


# @beacon[
#   id=engine-sb@return_boundary,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=The no-rule boundary (contract YTGG90 §§6.1, 6.10), where a return no authored rule handled is decided: the Switchboard off for the program, _switched_off (no provider, nobody woken, the line queued); else the policy read fresh through U1's lookup (unreadable: lane 2 with the reason), conductor_fork off answered by lane3_off before any import, otherwise the installed provider (U3's ForkLane) routed with the ReturnContext — owned honoured only through owned_return, and then nothing is delivered and the owner settles the return. Everything else is lane 2: one outcome-first notice through deliver, the no-match reason first.,
# ]
def _boundary(sb, store: Store, row: dict, act, w: dict, episode: dict, snapshot: dict, *, now=None,
              why: str | None = None) -> str:
    """The no-rule boundary (contract §§6.1, 6.10): the program's policy read fresh here through U1's own lookup;
    ``off`` answered by ``lane3_off``; an installed provider routed with the §6.10 context — ``owned`` honoured only
    through ``owned_return``, the durable-ownership predicate, and then **no delivery at all**: the episode claim
    records ``state: owned`` with ``owner: {action: ID}`` and the route closes done, its owner settling the return.
    Duplicate observations do not replace that claim; only a later authored arm can propose a new episode.
    Everything else — no provider, a
    failure, an unowned or unrelated action, an episode with no established return id, an unreadable policy — lane 2
    with its reason. While the Switchboard is off for the program no provider is called and nobody is woken: the
    return's line waits for the Conductor's next message (``_switched_off``)."""
    now = time.time() if now is None else now
    program = w.get("program")
    if not sb.live(program):
        reason = why or (snapshot.get("outcome") or {}).get("reason") or "no rule matched"
        return _switched_off(sb, store, row, act, w, episode, "wake", f"{w.get('target')} returned: {reason}.",
                             now=now)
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
    base_reason = str(route.get("reason") or "")
    if why and base_reason.endswith(f": {why}"):
        base_reason = base_reason[:-len(f": {why}")]
    text = _notice_text(sb, store, w, episode, snapshot,
                        outcome=(f"{why} · " if why else "") + (base_reason or "lane 2"))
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


# @beacon[
#   id=engine-sb@return_notice_text,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=Lane 2's one outcome-first notice text (contract YTGG90 §6.7; WorkOrder 6JAY76 W6), for the no-rule boundary and a matched wake: what returned and its outcome first, then the return id (or why none is established), the target and its output with the report's status and heading (as the engine's text.landed reads them from Meta), the source page, operation, label and rule (or no rule matched), the fixed fields read, the ids started for it (none in lane 2), the unresolved work — each prepared alternative still armed for this target with its cancel command, and the same operation's other targets still running — and the U1 receipt pointer (operation, page, input digest). One notice; the digest attaches as before.,
# ]
def _notice_text(sb, store: Store, w: dict, episode: dict, snapshot: dict, *, outcome: str,
                 rule_id: str | None = None) -> str:
    """The lane-2 notice for one return: outcome first, then what the Conductor needs to act without a lookup."""
    arms = w.get("return_arms") or {}
    arm = next(iter(arms.values()), {}) if arms else {}
    target = w.get("return_target") or {}
    raw = str(w.get("target") or "")
    socket = target.get("socket") or (raw if raw.startswith("[ap:") else None)
    native = target.get("session") or target.get("series") or (None if raw.startswith("[ap:") else raw or None)
    lines = [f"{socket or native} returned · {str(outcome).rstrip('.')}."]
    rid = (episode or {}).get("return_id")
    lines.append(f"Return id: {rid}." if rid else
                 f"Return id: not established ({(episode or {}).get('return_id_why') or 'no completion witness'}).")
    report = None
    if socket:
        try:
            s = sb.meta.socket(f"[ap:{_core(socket)}]")
            report = f"{s.status}{': ' + s.heading if getattr(s, 'heading', None) else ''}"
        except Exception:  # noqa: BLE001 — the output is named by its handle alone
            report = None
    lines.append(f"Target: {native or 'no native session'} · output {socket or 'none named'}"
                 + (f" ({report})" if report else "") + ".")
    if arm:
        lines.append(f"Source: page {arm.get('page')} · operation {arm.get('operation')} · {arm.get('label')} · "
                     + (f"rule {rule_id}." if rule_id else "no rule matched."))
    seen = (snapshot or {}).get("outcome") or {}
    if "value" in seen:
        read = f"{seen.get('source')} = {seen.get('value')!r}"
    elif seen.get("fields") is not None:
        read = f"{seen.get('source')} {seen.get('fields')!r}"
    else:
        read = f"{seen.get('source') or 'no source'}: {seen.get('reason') or 'unavailable'}"
    phase = ((snapshot or {}).get("native") or {}).get("raw_phase")
    lines.append(f"Fixed fields read: {read}" + (f" (its turn ended {phase})" if phase else "") + ".")
    lines.append("Started for this return: none.")
    unresolved = []
    for record in arms.values():
        for rid_, cid in sorted((record.get("commitments") or {}).items()):
            c = commitments.get(store, cid) if cid else None
            if c and c.get("state") in commitments.LIVE:
                unresolved.append(f"prepared alternative {c['label']} on [ap:{c['socket']}] (rule {rid_}) is still "
                                  f"{c['state']}; cancel it with oc.sh switchboard cancel {c['id']} --why-file F")
    operation = arm.get("operation")
    for r in store.read("SELECT * FROM sb_watches WHERE rule=? AND state <> 'closed'", (RETURN_WATCH_RULE,)) \
            if operation else ():
        other = watches.view(r)
        if other["id"] == w.get("id") or _core(other.get("program")) != _core(w.get("program")):
            continue
        for record in (other.get("return_arms") or {}).values():
            if record.get("operation") == operation:
                unresolved.append(f"{record.get('label')} ({other.get('target')}) is still running")
    lines.append("Unresolved: " + ("; ".join(unresolved) if unresolved else "none") + ".")
    if arm:
        lines.append(f"U1 receipt: operation {operation} of {arm.get('page')} "
                     f"(input {str(arm.get('input_sha256') or '?')[:12]}).")
    return " ".join(lines)              # one paragraph: a held notice is one digest line, byte for byte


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
        "digest": {"owner": "engine msg_messages", "program": program},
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
    """Reconcile the original Door identity, or its saved accepted receipt when that Door row is absent."""
    now = time.time() if now is None else now
    receipt = sb.seats.door.receipt(wake["key"])
    state = receipt.state if receipt is not None else ((wake.get("receipt") or {}).get("state"))
    if state in ("delivered", "pending"):
        message_id, session = (receipt.message_id, receipt.session) if receipt is not None else ((wake.get("receipt") or {}).get("message_id"), (wake.get("receipt") or {}).get("session"))
        attached = _take_attached(sb, row, episode, wake["key"], state)
        _observe_receipt(store, w, episode, wake=wake,
                         receipt={"state": state, "message_id": message_id, "session": session}, now=now)
        _finish_delivery(store, w, episode, now=now)
        return _close(store, row, act, "done",
                      {"settled": f"its notice is out under {(intent or {}).get('message_id')}", "receipt": state,
                       "digest": attached, "wake_key": wake["key"], "message_id": message_id, "session": session},
                      now=now)
    return _retain_delivery(store, row, w, episode,
                            {"held": "unknown", "receipt": state, "wake": wake,
                             "why": f"its wake is {state or 'unknown'}; the original message id is kept, never resent"},
                            now=now)


def _settle_route_send(sb, store: Store, row: dict, act, w: dict, episode: dict, wake: dict | None, *,
                       now=None) -> str:
    """Resume an unsent intended wake, or reopen a proved refusal through the existing same-key path.

    Unreadable/no-current registry answers retain this child. Failed/unproved actions are not resent; the exact
    pending Mail note's delivered state can finish the notice without buying a second native input.
    """
    now = time.time() if now is None else now
    route = episode.get("boundary") or {}
    notice = _route_notice(store, row, episode)
    text = notice.get("text") or f"{w.get('target')} returned: {route.get('reason')}."
    event = notice.get("event", row.get("event"))
    rule = notice.get("rule") or f"return:{row.get('rule')}"
    program = w.get("program")
    state, delivered, got_delivery = None, False, None
    if not sb.live(program):                      # off: nothing is sent; the notice keeps its identity until on
        return _retain_delivery(store, row, w, episode,
                                {"held": "off", "why": "the Switchboard is off for this program: nothing is woken; "
                                                       "the notice keeps its identity until it is on"}, now=now)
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
        message = prepared["message"] if prepared else text
        from . import LABEL
        got = actions.wake(store, sb.seats.door, wake, current["session"], message, label=LABEL, now=now)
        state = (got.get("receipt") or {}).get("state")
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
    """The persisted prepared mapping is reported as nothing taken (W2-C P3 retired Digest.take)."""
    fresh = return_actions._row(sb.store, row["id"], by_id=True) or row
    notice = ((fresh.get("evidence") or {}).get("notices") or {}).get(key) or episode.get("notice") or {}
    if notice.get("key") != key or "prepared" not in notice:
        return {"taken": 0, "why": "no exact prepared mapping was persisted for this wake; nothing taken"}
    return {"taken": 0, "digest_ids": notice["prepared"].get("digest_ids") or []}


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
#   comment=Start and PAGE escalation custody (contract YTGG90 §7): reconcile the existing Door receipt under its original key, report the persisted empty snapshot as taken 0 (W2-C P3 retired Digest.take), and reopen only a proved refusal through the existing again path. An unknown message is never resent; an undelivered notice stays with its original child.,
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
    if not sb.live(program):                      # off: nothing is sent; the notice keeps its identity until on
        return {"held": "off", "wake": wake,
                "why": "the Switchboard is off for this program: nothing is woken until it is on"}
    if wake is not None and wake["state"] == "intended":
        try:
            view = sb.meta.program(program, fresh=True)
            current, why = acting_conductor(view)
        except Exception as error:
            return {"held": "unknown", "why": f"its registry could not be read ({type(error).__name__})"}
        if not current:
            return {"held": "unknown", "why": why}
        prepared = _prepare_notice(sb, row, None, current["session"], program, text, event=event, rule=rule)
        message = prepared["message"] if prepared else text
        from . import LABEL
        got = actions.wake(store, sb.seats.door, wake, current["session"], message, label=LABEL, now=now)
        state = (got.get("receipt") or {}).get("state")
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
#   comment=U2's PAGE child (contract YTGG90 §§6.3, 6.8, 6.11; WorkOrder 6JAY76 W4): invoke or resume the target page's own U1 operation through execute_step, never its start separately — a matched page:OP row (OP the target page's run.id) and a scheduled clock:KEY row alike, under the plan stored at arming (planned again here when that read failed; unplannable, one exact notice). Each job's start row, tagged by this row, and its P9 label come from the target page's own jobs and sockets, never the arming page's; the rule:ID rules authored on the page rule are then armed on each worker it started (chain_after_page). Keep the operation, identity, journal and receipt link. Exceptions retain this owner. Unproved jobs have no once outcome; settlement resumes U1 once, then a still-unproved receipt is escalated once and waits on the Conductor without respawning. Running with a native id finishes; a supplied failed receipt is consumed without inventing native-refusal proof. A clock row whose stored plan names no page or operation sends one exact notice instead of a silent close.,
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
    page = process.get("page") or evidence.get("page")
    # the target page's own plan (W4): planned at arming; a plan that read nothing then is planned here, in the child
    plan = dict(process.get("plan") or evidence.get("plan") or {})
    if page and not plan.get("operation"):
        plan = _plan_page(_child_board(store), page)
    operation = plan.get("operation")
    if not page or not operation:
        return _page_unplanned(store, row, act, program, page, plan.get("unplanned") or "it names no page",
                               tag, now=now)
    # each job's identity is the target page's own: one start row per job whose socket the page names, under this
    # row's tag, intended before U1 starts it (the engine's counter sees it), and the P9 label of any commitment
    # armed on that same socket — never the arming page's jobs or sockets
    labels = {}
    for job in plan.get("jobs") or []:
        socket = job.get("socket")
        if not socket:
            continue                                    # a created socket: U1 names it; its row follows its start
        armed = commitments.armed_on(store, socket)
        if armed is not None and armed.get("rule") in tuple(RETURN_COMMITMENT_RULES) + ("author_to_worker",):
            labels[job["key"]] = armed["label"]
        start = actions.intend(store, "start_seat", event=None, rule=f"{tag}:{job['key']}", program=program,
                               target=str(socket), now=now)
        if start is not None:
            return_actions.intend_once(store, start)
    started = _started_rows(store, tag)
    _update_evidence(store, row, operation=operation, page=page, plan=plan, jobs=started, labels=labels)
    try:
        receipt = (run_operation(page, {"commitment_labels": labels, "jobs": started}) if run_operation is not None
                   else _invoke_operation(store, page, labels))
    except Exception as error:  # noqa: BLE001 — only this exact U1 operation may resume its existing journal
        return _pending(store, row, {"operation": operation, "page": page, "jobs": started,
                                    "why": f"{type(error).__name__}: {error}"[:300]})
    _finish_page_jobs(store, row, act, started, receipt, program=program, now=now)
    try:                                   # rule:ID rules authored on this PAGE rule, armed on its started workers
        _child_board(store).returns.chain_after_page(row, {**process, "plan": plan, "operation": operation},
                                                     receipt, now=time.time() if now is None else now)
    except Exception:  # noqa: BLE001 — a chain that cannot be armed never undoes the PAGE; its rule is lane 2
        pass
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


def _page_unplanned(store: Store, row: dict, act, program: str, page, why: str, tag: str, *, now=None) -> str:
    """A PAGE whose target page cannot be planned ran nothing (contract §6.2, §7): one exact notice through the
    existing wake owner — delivered, this once outcome is proved failed, because nothing ran; held or unknown, the
    row keeps that notice pending, the way ``_page_attention_notice`` does."""
    now = time.time() if now is None else now
    sb = _child_board(store)
    text = (f"{program}'s PAGE {page or '(none named)'} ({tag}) could not run: its page could not be planned "
            f"({' '.join(str(why).split())[:200]}). Nothing was started.")
    got = _resume_notice(sb, store, row, program, text, event=None, rule=f"return:{tag}:unplanned", now=now)
    if "delivered" in got:
        return _close(store, row, act, "failed", {"why": f"its page could not be planned: {why}", "notice": got},
                      now=now)
    return _pending(store, row, {"why": f"its page could not be planned: {why}", "notice": got},
                    owner="conductor" if "delivered" in got else "child")


def _invoke_operation(store: Store, page: str, labels: dict) -> dict:
    """The real U1 executor over its own runtime: the Workflowy client and the runtime are the imports inside this
    call, so a test replaces them without touching U1; the operation resumes from its own journal — completed
    effects never run again. Before cutover the store refuses with ``bookkeeping_migration_pending`` before any
    Workflowy client opens; the typed refusal propagates to this row's existing pending route, never a YAML retry."""
    import asyncio
    from conductor_bookkeeping import BookkeepingRuntime, _require_execution_store, execute_step
    from oc_seal import SealClient as Workflowy

    async def go():
        runtime = BookkeepingRuntime(None)
        runtime.store = store
        _require_execution_store(runtime)   # exit-75 gate: zero Workflowy calls before cutover
        async with Workflowy() as wf:
            runtime.wf = wf
            runtime.commitment_labels = labels
            return await execute_step(page, runtime=runtime)
    try:
        return asyncio.run(go())
    except ProgNotMigrated:                 # the typed gate itself: fail closed, never a YAML fallback
        raise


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
    the parent PAGE's continuation. A job U1 started with no row is recorded now, for the counter, against its
    produced socket (or job key when unavailable), never the running worker's session."""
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
            socket = ((receipt.get("produce") or {}).get("sockets") or {}).get(job)
            fresh = actions.intend(store, "start_seat", event=None, rule=f"{base_tag}:{job}", program=program,
                                   target=str(socket or job), now=now)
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


# --------------------------------------------------------------------------- the message surface (§§5.3, 6.7)

def _note_request(request) -> dict:
    """§6.7's record request, checked before any effect → ``{program, core, id, label, session, text}``; a request
    that is not exactly a record note is ReturnRuleError (``malformed_rule``), nothing written."""
    def refuse(why, field):
        raise ReturnRuleError(why, code="malformed_rule", field=field)
    if not isinstance(request, dict) or request.get("schema_version") != 1:
        refuse("The note request needs schema_version 1.", "schema_version")
    program, note_id, text = request.get("program"), request.get("id"), request.get("text")
    if not _core(program):
        refuse("The note request names no [ap:PROGRAM].", "program")
    if not isinstance(note_id, str) or not note_id.strip() or note_id != note_id.strip():
        refuse("The note request needs the sender's stable note id (no surrounding spaces).", "id")
    if request.get("kind") != "record":
        refuse("A quiet note is kind: record only; a question or a ruling takes the existing immediate send.",
               "kind")
    sender = request.get("sender")
    if not isinstance(sender, dict) or not isinstance(sender.get("label"), str) or not sender["label"].strip():
        refuse("The note request needs its sender's true label.", "sender.label")
    if sender.get("session") is not None and not isinstance(sender.get("session"), str):
        refuse("The sender's session is its exact id.", "sender.session")
    if not isinstance(text, str) or not text.strip():
        refuse("The note request needs its exact attributed text.", "text")
    return {"program": f"[ap:{_core(program)}]", "core": _core(program), "id": note_id,
            "label": " ".join(sender["label"].split()), "session": sender.get("session"), "text": text}


def _message_request(request) -> dict:
    """§6.7's return-message request → ``{schema_version, attachment_id, program, session, text}``, checked before
    any effect (ReturnRuleError ``malformed_rule``)."""
    def refuse(why, field):
        raise ReturnRuleError(why, code="malformed_rule", field=field)
    if not isinstance(request, dict) or request.get("schema_version") != 1:
        refuse("The message request needs schema_version 1.", "schema_version")
    for name in ("attachment_id", "session"):
        if not isinstance(request.get(name), str) or not request[name].strip():
            refuse(f"The message request needs its {name}.", name)
    if not _core(request.get("program")):
        refuse("The message request names no [ap:PROGRAM].", "program")
    if not isinstance(request.get("text"), str):
        refuse("The message request needs the question's exact text.", "text")
    return {"schema_version": 1, "attachment_id": request["attachment_id"],
            "program": f"[ap:{_core(request['program'])}]", "session": request["session"], "text": request["text"]}


def _note_title(note: dict) -> str:
    return f"{NOTE_MARK}{note['label']} · {note['id']}"


def _note_content(note: dict, *, by: str, now: float) -> str:
    """The record's note: its ``conductor_note`` header (sender, id, time, the actual caller), then the exact text."""
    import yaml
    from datetime import timezone
    header = {"conductor_note": {
        "schema_version": 1, "program": note["program"], "id": note["id"], "kind": "record",
        "sender": {"session": note["session"], "label": note["label"]}, "caller": by,
        "at": datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}}
    block = yaml.safe_dump(header, sort_keys=False, allow_unicode=True, default_flow_style=False, width=10_000)
    return f"```yaml\n{block}```\n\n{note['text']}"


_NOTE_HEADER = re.compile(r"\A```yaml\n(conductor_note:[\s\S]*?)```\n\n")


def _note_parts(body: str) -> tuple[dict | None, str]:
    """A record's (header, exact text); no header: (None, body)."""
    import yaml
    m = _NOTE_HEADER.match(body or "")
    if m is None:
        return None, body or ""
    try:
        header = (yaml.safe_load(m.group(1)) or {}).get("conductor_note")
    except Exception:  # noqa: BLE001 — an unparsed header is no witness
        return None, body
    return (header if isinstance(header, dict) else None), body[m.end():]


def _note_of_line(text: str) -> str | None:
    m = re.search(r"· (\[ap:[A-Za-z0-9]+\]) · no answer requested\.$", text or "")
    return m.group(1) if m else None


def _ap_of(name: str) -> str | None:
    m = re.search(r"\[ap:[A-Za-z0-9]+\]", name or "")
    return m.group(0) if m else None


def _reply_of(value) -> dict:
    if isinstance(value, dict):
        return value
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _note_invocation(key: str, step: str) -> str:
    """The record's stable invocation key (contract §6.7): the same note id, the same Workflowy invocation, in any
    process — the daemon recovers or refuses a repeat under it, never a second capture."""
    from workflowy_invocation import derive_invocation_id
    return derive_invocation_id("opencode-companion/u2", key, step)


async def _with_note_client(work):
    if NOTE_CLIENT is not None:
        client = NOTE_CLIENT()
    else:
        from oc_common import WorkflowyHTTP
        client = WorkflowyHTTP()
    async with client as wf:
        return await work(wf)


async def _record_home(program: str) -> tuple[str, str]:
    """The program's record home through the existing rule (``oc_steer.program_record_home``: its 📁 Working notes,
    else its root)."""
    if RECORD_HOME is not None:
        got = RECORD_HOME(program)
        return (await got) if hasattr(got, "__await__") else got
    import oc_steer
    return await oc_steer.program_record_home(program)


async def _find_note(wf, note: dict, homes) -> str | None:
    """The note's record already in Workflowy, found by its witness: a child of a record home titled for this note
    id whose ``conductor_note`` header names this program and id. One with the same text → its AP; none → None.
    Another text under the same id is an input conflict; two records claiming it are never guessed between."""
    from oc_common import cached_children
    matches = []
    for home in dict.fromkeys(h for h in homes if h):
        try:
            _, kids = await cached_children(wf, home)
        except Exception as error:  # noqa: BLE001 — an unlisted home proves nothing: nothing is captured blind
            raise ReturnEffectError(f"the record home {home} could not be listed ({type(error).__name__}); nothing "
                                    "was captured or queued — repeat the same note id",
                                    receipt={"note": None, "digest_id": None}) from None
        for row in kids:
            name = str(row.get("name") or "")
            if NOTE_MARK not in name or not name.rstrip().endswith(f" · {note['id']}"):
                continue
            title, body = await wf.read_note(row.get("uuid"))
            header, text = _note_parts(body[1:] if body.startswith("\n") else body)
            if header and _core(header.get("program")) == note["core"] and str(header.get("id")) == note["id"]:
                matches.append((_ap_of(title) or _ap_of(name) or row.get("uuid"), text))
    if not matches:
        return None
    if len(matches) > 1:
        raise ReturnEffectError(f"{len(matches)} records claim the note id {note['id']} "
                                f"({', '.join(str(m[0]) for m in matches)}); none is guessed between and none replaced",
                                receipt={"note": None, "digest_id": None, "records": [m[0] for m in matches]})
    ap, text = matches[0]
    if text != note["text"]:
        raise ReturnRuleError(f"The note id {note['id']} is already recorded at {ap} with another text; the same "
                              "note id adopts only the same note.", code="input_conflict", field="id")
    return ap


async def _publish_note(sb, wf, note: dict, *, key: str, by: str, now: float) -> dict:
    """§6.7's record, line and freeze, in that order: the record found by its witness or captured under its stable
    invocation key and read back; then its one keyed with_next Mail line; then the write-once freeze."""
    parent, where = await _record_home(note["program"])
    receipt = {"note": None, "digest_id": None, "home": where}
    ap = await _find_note(wf, note, [parent, note["program"]])
    state = "adopted" if ap else "recorded"
    if ap is None:
        content = _note_content(note, by=by, now=now)
        params = {"parent_handle": parent, "name": _note_title(note), "content": content, "ap_id": "auto",
                  "record_kind": "note"}
        try:
            reply = _reply_of(await wf.call("anchor", "point.capture", params,
                                            invocation_id=_note_invocation(key, "capture")))
        except Exception as error:  # noqa: BLE001 — a lost reply: the record may exist; never a replacement
            raise ReturnEffectError(f"the record's capture reply is unknown ({type(error).__name__}: "
                                    f"{' '.join(str(error).split())[:160]}); nothing was queued — repeat the same "
                                    "note id to adopt it", receipt=receipt) from None
        error = reply.get("error") if isinstance(reply.get("error"), dict) else ({} if not reply.get("error")
                                                                                 else {"message": reply["error"]})
        if reply.get("success") is not True or error:
            if error.get("code") in ("upstream_outcome_unknown", "invocation_key_conflict") or \
                    error.get("outcome") == "unknown":
                ap = await _find_note(wf, note, [parent, note["program"]])   # the key already holds a capture
                if ap is None:
                    raise ReturnEffectError(f"the record's capture is unknown ({error.get('code')}); nothing was "
                                            "queued — repeat the same note id", receipt=receipt)
                state = "adopted"
            else:
                raise ReturnEffectError(f"the record was refused ({error.get('code') or 'no acknowledgement'}: "
                                        f"{' '.join(str(error.get('message') or '').split())[:160]}); nothing was "
                                        "queued", receipt=receipt, failed=True)
        else:
            from conductor_bookkeeping import _capture_target
            target = _capture_target(reply)
            if not target:
                raise ReturnEffectError("the capture acknowledgement names no single created record; nothing was "
                                        "queued — repeat the same note id", receipt=receipt)
            try:
                name, body = await wf.read_note(target)
            except Exception as error:  # noqa: BLE001 — unread is unacknowledged: never queued before its readback
                raise ReturnEffectError(f"the record {target} could not be read back ({type(error).__name__}); "
                                        "nothing was queued — repeat the same note id",
                                        receipt={**receipt, "note": target}) from None
            if (body[1:] if body.startswith("\n") else body) != content:
                raise ReturnEffectError(f"the record {target}'s readback differs from its submitted text; nothing "
                                        "was queued", receipt={**receipt, "note": target})
            ap = _ap_of(name) or target
    receipt["note"] = ap
    try:
        did = _queue_note(sb, note["program"], NOTE_LINE.format(sender=note["label"], note=ap), about=f"note:{ap}",
                          now=now, key=key)
    except Exception as error:  # noqa: BLE001 — the record stays; the same note id repairs the pending line
        raise ReturnEffectError(f"the record {ap} is published; its queue line is pending ({type(error).__name__}: "
                                f"{' '.join(str(error).split())[:160]}) — repeat the same note id to queue it",
                                receipt=receipt) from None
    receipt["digest_id"] = did
    await _freeze_note(wf, ap, note, key=key, receipt=receipt)
    return {"note": ap, "digest_id": did, "mail_id": f"M-{did}", "state": state, "home": where, "frozen": True}


async def _freeze_note(wf, ap: str, note: dict, *, key: str, receipt: dict) -> None:
    """The completed record frozen through the existing write-once owner (``node.freeze``, basis write_once), its
    own status deciding a lost or unclear reply; still unproved, the sender's receipt says so (exit 3)."""
    async def frozen() -> bool:
        try:
            reply = _reply_of(await wf.call("node", "freeze.status", {"handle": ap}))
        except Exception:  # noqa: BLE001 — unread status proves nothing
            return False
        roots = (reply.get("detail", reply) or {}).get("frozen_roots") or []
        return len(roots) == 1 and not roots[0].get("contested")
    if await frozen():
        return
    try:
        reply = _reply_of(await wf.call("node", "freeze", {"handles": [ap], "basis": "write_once",
                                                           "basis_ref": note["program"], "by": "Switchboard note"},
                                        invocation_id=_note_invocation(key, "freeze")))
        detail = reply.get("detail", reply) or {}
        if reply.get("success") is not False and not detail.get("refused") and detail.get("frozen"):
            return
    except Exception:  # noqa: BLE001 — the freeze owner's own status decides below
        pass
    if await frozen():
        return
    raise ReturnEffectError(f"the record {ap} and its line are published; its write-once freeze is unproved — "
                            "repeat the same note id to finish it", receipt=receipt)


# @beacon[
#   id=engine-sb@return_message_action,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=The prepare_message action body (contract YTGG90 §§6.7, 6.11), under its action's claim and once key: the session checked against the program's current Conductor by the qualified rule (acting_conductor on a fresh Meta view); the current Conductor gets the text unchanged with no digest ids (W2-C P3 retired the Digest snapshot), anyone else, or an unreadable registry, the same text unchanged with no ids. A preparer that died is settled, never re-run, as an unattached receipt. Only the receipt is stored; nothing is sent or taken.,
# ]
def message_action(store: Store, row: dict, act, *, now=None, settle: bool = False, sb=None) -> str:
    """One attachment's snapshot receipt, closed on its action and once key: ``{attachment_id, program, session,
    message, digest_ids, state}`` with ``state`` ``prepared`` · ``not_conductor`` · ``no_conductor`` · ``unknown`` ·
    ``unattached`` (and ``why`` whenever nothing was attached)."""
    request = ((return_actions._row(store, row["id"], by_id=True) or row).get("evidence") or {}).get("request") or {}
    text = request.get("text") if isinstance(request.get("text"), str) else ""
    receipt = {"attachment_id": request.get("attachment_id"), "program": request.get("program"),
               "session": request.get("session")}
    if settle:
        receipt.update(message=text, digest_ids=[], state="unattached",
                       why="its preparer stopped before its snapshot was recorded: nothing was attached and the "
                           "program's lines stay queued for the next message")
    else:
        sb = sb if sb is not None else _child_board(store)
        try:
            reading = acting_conductor(sb.meta.program(request.get("program"), fresh=True))
            current, why = reading
            unknown = reading.status == ConductorStatus.UNKNOWN
        except Exception as error:  # noqa: BLE001 — the registry itself unread: UNKNOWN, never a guess
            current, why, unknown = None, f"its registry could not be read ({type(error).__name__})", True
        if current and current.get("session") == request.get("session"):
            receipt.update(message=text, digest_ids=[], state="prepared")
        else:
            state = "not_conductor" if current else ("unknown" if unknown else "no_conductor")
            receipt.update(message=text, digest_ids=[], state=state,
                           why=(f"{request.get('session')} is not {request.get('program')}'s current Conductor "
                                f"({current.get('session')} is)") if current else why)
    _close(store, row, act, "done", receipt, now=now)
    return f"prepare_message {row['id']}: {receipt['state']} ({len(receipt['digest_ids'])} line(s) attached)"
