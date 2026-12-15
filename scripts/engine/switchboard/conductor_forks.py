"""U3's fork lane on the one engine (contract [ap:1AJIEE] §§5.1–5.2, 6.1–6.6, 6.11, 7; gate P3): the lane-3 provider
U2's code-owned slot names (``return_lanes.LANE3_PROVIDER``), and the detached handling action that carries one return
through a Conductor fork to its one settled U1 page.

What a caller learns:

- ``adoption(program, policy, switch)`` — the fork lane's adoption record over the return loop's one rule,
  ``conductor_return_rules.return_loop_adopted`` (the same function U2's ``return_loop_enabled`` decides with): the
  program's own policy says ``return_loop: adopted`` AND the engine switch has it live in stage 2. A missing or
  unreadable field, or an unknown switch, is not adopted; the stage-2 switch alone never adopts.
- ``ForkLane(switchboard)`` — the provider. ``route(context)`` runs in U2's routing child at the no-rule boundary,
  after explicit off was ruled out: it reads the program's adoption (``adoption`` over the ReturnContext's policy and
  the engine's switch) and answers lane 2 at once when it is not adopted, applies P1's ``select_fork`` to the
  ReturnContext, and answers ``{route: "owned", action: ID}`` only
  after the handling action's ``sb_actions`` row names this exact ``{watch, return_id}`` and its once key is durable;
  anything else is ``{route: "conductor", reason}``, U2's lane 2. ``manual_entry`` / ``transfer_manual`` are the engine
  half of an adopted manual self-call's transfer (§6.3): the episodes lane 2 delivered into the base's current input
  join the program's handling action; the door's own call launches attempt 1 and records it (``manual_launched``).
- ``action(store, row, act, ...)`` — the registered ``fork_return`` handler, run only in U2's detached action child
  (``oc.sh switchboard return-action --id``): the chain advances one durable phase at a time — packet, arm, proof,
  launch, the fork's bounded observation, its page, U1's one operation, one keyed delta, the episodes' settlement and
  the named wake — and returns pending whenever a phase waits, for U2's existing settler to resume it. ``advance`` is
  the same chain for an async caller.
- ``proof(action_id, attempt, candidate)`` — the short store transaction binding one attempt's reserved candidate
  (an identical repeat adopts; a different candidate is an input conflict). The doors keep reading the arm through
  P2's read-only ``conductor_fork_return.resolve_return_action``; automatic arms live in the return watch's body, and
  a manual action's automatic retry arm lives on its ``sb_actions`` row (since its lane-2 watch closed at delivery).
- The packet (P4, contract §§6.4, 6.7–6.8): ``conductor_loads.packet_material`` against the base's recorded inventory —
  the baton identified or replaced whole, standing-source deltas only, and §6.8's one act chunk; the inventory used
  is kept on the action and reused for the same base, never updated by a fork's reads. Each return's output is read
  at its current Result/PARTIAL/Continuation boundary — never the preserved instruction prompt — with its
  report-detail children in source order (§6.4 item 2); a required return or baton that cannot be obtained hands
  the return to the base (``RequiredSourceGap``), never a packet with the gap named inside it. Warmth (§6.10) is
  U2's own reconciler (``return_lanes._warm``: ``retain_wait`` / ``release_wait``) after the page's execution and
  settlement; the one sender stays ``oc_base_warm.tick_one``.
- ``head`` / ``waiting_behind`` — program serialization: the program's oldest unfinished handling action is the only
  one with a running child; U2's settler leaves the others pending (``return_actions.settle``'s narrow fork case).
- ``fork_cost_fields(evidence)`` — what a settled action adds to its episode's ``returns.jsonl`` record for T7 (§6.11):
  its entry, every launched attempt with its paid-call join or gap, and the call-id union, on a base fallback too.

What it keeps out: no private database, queue, poller, timer or starter. The store is the engine's (``sb_actions``
evidence and the watch body), the queue is the one mailbox (a ``with_next`` note with a ``fork:ID:delta`` key), every wake is
U2's ``_resume_notice`` through the Door, every start is U1's executor, and the fork itself is P2's door. A model never
chooses here: the fork reads and judges; this module carries its page.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import secrets
import subprocess
import time
import uuid
from pathlib import Path

from ..store import ProgNotMigrated, Store
from . import actions, digest, return_actions, return_lanes, watches

KIND = "fork_return"
WAKES = ("none", "halt", "manager", "dan", "unit", "wave")
FORK_BATCH = 3                        # [ap:1AJIEE] §6.6: the default fork_batch wake threshold, a program setting
FORK_WAIT_S = 540                     # one bounded observation of a running fork or a busy base (the existing bound)
ATTEMPTS = 2                          # §6.5: one automatic retry of a definite failed fork, never a third
CLAUDE_VARIANTS = ("low", "medium", "high", "xhigh", "max")
LAUNCHER = Path(__file__).resolve().parents[2] / "oc.sh"

# Seams (production leaves every one None): the native and Workflowy reads a test controls by module attribute.
ADOPTION = None       # (program, policy) → adoption record or None (default: ``adoption``, policy AND stage 2)
BASE_CONTEXT = None   # session → window fraction or observation (default: checks.context_of)
OUTPUT_SIZE = None    # handle → {bytes, metric: subtree_utf8_bytes, basis} (default: Workflowy's size-only tree metric)
BASE_FACTS = None     # session → {generation, message, model, variant, variants}
STATE_READER = None   # program → {handle, note}: the current baton (default: U1's own _light_context)
LAUNCH = None         # action id → P2's door result (default: oc_seat.start_return_conductor_fork)
LAUNCH_MANUAL = None  # (action id, captured manual proof, delivery) → the manual launch (default: the door's own
                      # call launches attempt 1 and records it, _manual_door_launch)
FORK_WAIT = None      # (session, max_s) → {phase: ended|running|unknown, final}; a boundary may still name failed
FORK_CALLS = None     # session → paid-call ids or None (default: the usage ledger's calls, read-only; none is a gap)
FIND_PAGE = None      # (program, action, attempt) → a page handle that attempt already landed, or None (default: a
                      # Workflowy search of the program for this action's conductor_fork_return, each hit validated)
RUN_OPERATION = None  # page → U1's receipt (default: U2's _invoke_operation, U1's execute_step)
WORKFLOWY = None      # () → an async Workflowy client for the defaults above (default: oc_seal.SealClient)
USAGE_LEDGER = None   # the usage ledger's path for FORK_CALLS' default (default: usage_db_store.DEFAULT_DB)
MATERIAL = None       # (program, material context) → the same context with ``sources`` (default: _material_context,
                      # U1's context reader and whole-note point.reads, read-only)
BASE_INVENTORY = None  # (program, base) → the base's recorded inventory or None (default: carried from the context
                       # or from this base's newest earlier fork action; never updated by a fork's reads)
CHILDREN = None        # handle → [{"handle", "title"}]: a node's direct children in source order (default: the
                       # Workflowy client's own children reader; an unreadable inventory is a required-source gap)


class RequiredSourceGap(RuntimeError):
    """A packet source §6.4 requires could not be obtained (contract [ap:1AJIEE] §6.4): the owned action hands the
    return to the base instead of launching an apparently complete packet with a gap inside it."""


def _lanes():
    from . import return_lanes
    return return_lanes


def _core(handle):
    return _lanes()._core(handle)


def _sha(text) -> str:
    return hashlib.sha256(str(text or "").encode("utf-8")).hexdigest()


def _note_lines(note: str) -> list:
    """A note's lines as the shared landing reader numbers them (CRLF and lone CR read as LF); its final newline ends
    the last line and opens no empty one."""
    from oc_landing import scan_note
    lines = list(scan_note(note or "")[0])
    if lines and lines[-1] == "":
        lines.pop()
    return lines


def _row(store: Store, action_id) -> dict | None:
    return return_actions._row(store, int(action_id), by_id=True)


def _merge(store: Store, action_id, **fields) -> dict:
    """Merge fields into one handling action's evidence (a None value removes its key), in one short sb write."""
    with store.write("sb") as tx:
        current = tx.execute("SELECT evidence FROM sb_actions WHERE id=?", (int(action_id),)).fetchone()
        evidence = json.loads(current["evidence"]) if current and current["evidence"] else {}
        for key, value in fields.items():
            if value is None:
                evidence.pop(key, None)
            else:
                evidence[key] = value
        tx.execute("UPDATE sb_actions SET evidence=? WHERE id=?", (json.dumps(evidence, sort_keys=True), int(action_id)))
    return evidence


def last_context(store: Store, action_id) -> dict:
    """The ReturnContext a handling action was claimed from (its evidence keeps it, policy included)."""
    return dict(((_row(store, action_id) or {}).get("evidence") or {}).get("context") or {})


# @beacon[
#   id=engine-sb@fork_head,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=U3's program serialization through page settlement (contract 1AJIEE §2 inv. 4, §7): the oldest unfinished handling action is the head. A settled page waiting only on its named or batch wake no longer holds that slot, and its original wake reconciles independently. Queued actions retain their once keys without a child until their turn; other programs are never consulted.,
# ]
def head(store: Store, program) -> dict | None:
    """The oldest action still handling a return; a settled page's pending wake holds no fork slot."""
    core = _core(program)
    for r in store.read("SELECT id, program FROM sb_actions WHERE kind=? AND would=0 AND state='intended' ORDER BY id",
                        (KIND,)):
        if _core(r["program"]) == core:
            row = _row(store, r["id"])
            if ((row or {}).get("evidence") or {}).get("phase") != "wake":
                return row
    return None


def waiting_behind(store: Store, row: dict) -> int | None:
    """The head this handling action waits behind, or None (it is the head, or not a fork action)."""
    if (row or {}).get("kind") != KIND or row.get("state") != "intended" \
            or (row.get("evidence") or {}).get("phase") == "wake":
        return None
    first = head(store, row.get("program"))
    return first["id"] if first and first["id"] != row["id"] else None


def _workflowy(go):
    """Run ``go(wf)`` with one Workflowy client (``WORKFLOWY``, tests; else the CLI's own SealClient) in this process."""
    async def run():
        if WORKFLOWY is not None:
            client = WORKFLOWY()
        else:
            from oc_seal import SealClient
            client = SealClient()
        async with client as wf:
            return await go(wf)
    return asyncio.run(run())


def output_size(handle) -> dict:
    """``OUTPUT_SIZE``'s default (contract 1AJIEE §6.2 signal 2): the output node's Workflowy ``tree`` metric — the
    title and note bytes of it and every descendant, as the size-only source reports them (the archive alerts' one
    reader), never a body read; with its basis and snapshot time, or the reason it is unavailable."""
    if not handle or not str(handle).startswith("[ap:"):
        return {"unavailable": "the return names no output node"}
    import oc_archive_alerts
    at = time.time()
    size = _workflowy(lambda wf: oc_archive_alerts.tree_bytes(wf, str(handle)))
    if not isinstance(size, int) or isinstance(size, bool):
        return {"unavailable": f"the size-only tree metric of {handle} could not be read"}
    return {"bytes": size, "metric": "subtree_utf8_bytes", "at": at,
            "basis": f"Workflowy tree metric of {handle} (node.ancestors subtree_bytes: title and note bytes of the "
                     "node and every descendant)"}


_FOUND = re.compile(r"^Matched \d+ lines? in ([0-9a-f]{8}-[0-9a-f-]{27,}) \"(\[ap:[A-Za-z0-9]+\])?", re.M)


def landed_pages(program, action_id) -> list[str]:
    """The pages under ``program`` whose note names this action in a ``conductor_fork_return`` mapping (one cached
    Workflowy search, ``action: "ID"`` as the mapping writes it), each by its AP-ID or UUID; candidates only."""
    query = r"action:\s*['\"]?" + re.escape(str(action_id)) + r"\b"

    async def go(wf):
        return await wf.call("node", "search", {"root_handle": str(program), "query": query, "is_regex": True,
                                                "context_lines": 0, "max_matches": 50})
    text = _workflowy(go)
    return [ap or uuid for uuid, ap in _FOUND.findall(str(text or ""))]


def fork_calls(session) -> list[str] | None:
    """``FORK_CALLS``' default, the paid-call join (contract 1AJIEE §6.11): the usage ledger's call ids for the fork's
    own native session (and its native subagents), read-only. None — a gap, never a measured zero — when the ledger or
    the session's rows are not there yet."""
    import sqlite3
    if not session:
        return None
    if USAGE_LEDGER is not None:
        path = Path(USAGE_LEDGER)
    else:
        from usage_db_store import DEFAULT_DB
        path = Path(DEFAULT_DB)
    if not path.exists():
        return None
    try:
        db = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)
        try:
            rows = db.execute("SELECT id FROM calls WHERE session_id=? OR session_id LIKE ? ORDER BY timestamp, id",
                              (str(session), f"{session}/agent-%")).fetchall()
        finally:
            db.close()
    except sqlite3.Error:
        return None
    return [r[0] for r in rows] or None


# @beacon[
#   id=engine-sb@fork_cost_fields,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=What a settled fork action adds to its episode's returns.jsonl record for T7 (contract 1AJIEE §§6.3, 6.11; Ledger U2U3-L11): entry (automatic or manual; a manual entry also keeps first_look_input_id, the base input lane 2 delivered it to), fork_attempts (each launched attempt's session, outcome and paid-call join or named gap), fork_call_ids (the union over every attempt, a retry's or a base fallback's failed attempts included) and fork_call_ids_gap when any attempt has no join. Read-only over the action evidence; what a fork does is unchanged.,
# ]
def fork_cost_fields(evidence: dict) -> dict:
    """The fork cost a handling action's episode observation carries (contract 1AJIEE §§6.3, 6.11), from the action's
    own evidence: its ``entry`` (``manual`` keeps the lane-2 first look's base input as ``first_look_input_id``), each
    launched native attempt with its paid-call join or its named gap, the call-id union over every attempt, and
    ``fork_call_ids_gap`` naming any attempt without a join — an unmeasured attempt, never a zero."""
    ev = evidence or {}
    out = {}
    if ev.get("entry"):
        out["entry"] = ev["entry"]
    first = (ev.get("delivery") or {}).get("input_id") if ev.get("entry") == "manual" else None
    if first:
        out["first_look_input_id"] = first
    launched = [a for a in ev.get("attempts") or [] if a.get("native_id")]
    if not launched:
        return out
    rows, union, gaps = [], [], []
    for a in launched:
        one = {"attempt": a.get("attempt"), "session": a["native_id"]}
        outcome = a.get("outcome") or ("page" if a.get("attempt") == ev.get("page_attempt") else None)
        if outcome:
            one["outcome"] = outcome
        if a.get("call_ids") is not None:
            one["call_ids"] = list(a["call_ids"])
            union.extend(a["call_ids"])
        else:
            one["call_ids_gap"] = a.get("call_ids_gap") or "unavailable: no paid-call join was read for this attempt"
            gaps.append(str(a.get("attempt")))
        rows.append(one)
    out["fork_attempts"] = rows
    if len(gaps) < len(launched):
        out["fork_call_ids"] = list(dict.fromkeys(union))
    if gaps:
        out["fork_call_ids_gap"] = (f"attempt {', '.join(gaps)} has no paid-call join: its calls are unmeasured, "
                                    "never zero")
    return out


def _door_receipt(got: dict | None) -> dict | None:
    """The hand-back's native identity for the base's observation: the wake row's own receipt when it took one, else
    the Door's receipt ``_resume_notice`` reconciled after a restart (the row never took it; the delivered session
    and the receipt's message id); None when neither proves one."""
    got = got or {}
    own = (got.get("wake") or {}).get("receipt") or {}
    if own.get("session") and own.get("message_id"):
        return own
    door = got.get("receipt") or {}
    if got.get("delivered") and door.get("message_id") and door.get("state") in ("delivered", "pending"):
        return {"state": door["state"], "session": got["delivered"], "message_id": door["message_id"]}
    return None


def has_deliveries(store: Store, program, base) -> bool:
    """Whether U2's lane 2 delivered any episode of ``program`` into ``base`` (any input_id); lets OpenCode skip its
    session-history read on ordinary non-return calls when no episode was ever delivered to this base."""
    if not base:
        return False
    lanes, core = _lanes(), _core(program)
    for r in store.read("SELECT * FROM sb_watches WHERE rule=?", (lanes.RETURN_WATCH_RULE,)):
        w = watches.view(r)
        if _core(w.get("program")) != core:
            continue
        for ep in lanes._episode_records(w).values():
            value = (ep.get("observation") or {}).get("value") or {}
            if ep.get("return_id") and value.get("base_session") == base and value.get("input_id"):
                return True
    return False


def manual_attempt_of(store: Store, native_id) -> dict | None:
    """The adopted manual handling action whose attempt 1 is the native fork ``native_id`` (the manual door's own
    launch receipt, ``manual_launched``), read-only → ``{action, state, phase}``, or None: the fork is not an adopted
    manual action's attempt 1 (WorkOrder [ap:LPP1YU] U3F-W1: its call's own wait then keeps today's words)."""
    if not native_id or not store.read("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sb_actions'"):
        return None
    for r in store.read("SELECT id, state, evidence FROM sb_actions WHERE kind=? ORDER BY id DESC", (KIND,)):
        try:
            ev = json.loads(r["evidence"] or "{}")
        except ValueError:
            continue
        launched = (ev.get("manual_launch") or {}) if isinstance(ev, dict) else {}
        if (ev.get("entry") == "manual" and launched.get("attempt") == 1
                and launched.get("native_id") == str(native_id)):
            return {"action": r["id"], "state": r["state"], "phase": ev.get("phase")}
    return None


def startup_record(store: Store, program, base) -> dict | None:
    """The newest startup inventory ``record_base_inventory`` holds for ``base`` in ``program`` (only startup records,
    never an earlier fork action's inventory), read-only, or None. ``oc.sh conductor_loads summary --record`` reads it
    to add the parts this call printed to the parts the same base was already printed of the same material."""
    if not base or not store.read("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sb_actions'"):
        return None
    core = _core(program)
    for r in store.read("SELECT id, program, evidence FROM sb_actions WHERE kind=? AND target=? ORDER BY id DESC",
                        (KIND, str(base))):
        if _core(r["program"]) != core:
            continue
        try:
            ev = json.loads(r["evidence"] or "{}")
        except ValueError:
            continue
        if isinstance(ev, dict) and ev.get("record") == "base_inventory" and isinstance(ev.get("base_inventory"), dict):
            return ev["base_inventory"]
    return None


# @beacon[
#   id=engine-sb@record_base_inventory,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=The startup-inventory recorder (contract 1AJIEE §6.7, "record the exact source witnesses in the base inventory"): one already-settled fork_return record row in U3's own sb_actions rows (entry startup, no returns, no attempts, never intended, so no settler, head or child ever sees it), keyed by the base's native session, whose evidence carries the inventory oc.sh conductor_loads summary --record printed into that base. ForkLane._base_inventory reads the newest one for the base; an identical repeat is the same row.,
# ]
def record_base_inventory(store: Store, program, base, inventory: dict, *, now=None) -> int:
    """Record what an adopted fresh base loaded at startup, for ``ForkLane._base_inventory`` → the record row's id."""
    if not base or not isinstance(inventory, dict) or inventory.get("entries") is None:
        raise ValueError("a base session and a startup inventory with its entries are required")
    actions.ensure(store)
    now = time.time() if now is None else now
    held = {**inventory, "base": str(base)}
    rule = f"fork-base:{_core(program)}:{base}:{_sha(json.dumps(held, sort_keys=True))[:16]}"
    key = actions.key_of(KIND, None, None, rule)
    evidence = {"record": "base_inventory", "entry": "startup", "phase": "recorded", "returns": [], "attempts": [],
                "base": {"id": str(base)}, "base_inventory": held}
    with store.write("sb") as tx:
        found = tx.execute("SELECT id FROM sb_actions WHERE key=?", (key,)).fetchone()
        if found:
            return found["id"]
        return tx.execute("INSERT INTO sb_actions(kind, event, commitment, rule, program, target, key, state, would, "
                          "intended_at, done_at, evidence) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                          (KIND, None, None, rule, program, str(base), key, "done", 0, now, now,
                           json.dumps(evidence, sort_keys=True))).lastrowid


def delivered_to(store: Store, program, base, input_id) -> list[dict]:
    """The episodes U2's lane 2 delivered into ``base``'s input ``input_id`` (each episode's Door receipt, kept on its
    observation as ``base_session`` and ``input_id``), oldest return first: ``[{watch, return_id}]``."""
    if not (base and input_id):
        return []
    lanes, core, found = _lanes(), _core(program), []
    for r in store.read("SELECT * FROM sb_watches WHERE rule=?", (lanes.RETURN_WATCH_RULE,)):
        w = watches.view(r)
        if _core(w.get("program")) != core:
            continue
        for ep in lanes._episode_records(w).values():
            value = (ep.get("observation") or {}).get("value") or {}
            if ep.get("return_id") and value.get("base_session") == base and value.get("input_id") == input_id:
                found.append((str(ep.get("owner_returned_at") or ep.get("returned_at") or ""),
                              int(ep.get("route_action") or 0), {"watch": w["id"], "return_id": ep["return_id"]}))
    seen, out = set(), []
    for _, _, ret in sorted(found, key=lambda t: (t[0], t[1])):
        if ret["return_id"] not in seen:
            seen.add(ret["return_id"])
            out.append(ret)
    return out


def action(store: Store, row: dict, act, *, now=None, settle: bool = False) -> str:
    """The registered ``fork_return`` handler (U2's action child): the chain on the child's own board."""
    lane = ForkLane(_lanes()._child_board(store))
    return lane.step_action(row, act, now=now)


def _variants(model) -> list[str] | None:
    return list(CLAUDE_VARIANTS) if str(model or "").startswith(("claude", "anthropic/claude")) else None


# @beacon[
#   id=engine-sb@fork_adoption,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=The fork lane's adoption (Conductor ruling 53GJN0): decided by the return loop's one rule, conductor_return_rules.return_loop_adopted, the same function U2's return_loop_enabled calls — the program's own policy mapping says return_loop: adopted AND the engine switch has the program live in stage 2 (opted in, not off). Answers the adoption record the action keeps, or None; a missing or unreadable field or an unknown switch is not adopted, with no refusal or warning; the stage-2 switch alone never adopts.,
# ]
def adoption(program, policy, switch) -> dict | None:
    """The adoption record the fork lane keeps, or None: the program's own DECISION (its policy's ``return_loop:
    adopted``) and the engine's stage-2 switch, both, as ``conductor_return_rules.return_loop_adopted`` decides;
    anything missing, unreadable or unknown is not adopted."""
    from conductor_return_rules import return_loop_adopted
    if not return_loop_adopted(policy, switch):
        return None
    return {"owner": "the program's policy (return_loop: adopted) and the engine switch (stage 2 live)",
            "scope": _core(program), "policy": {"return_loop": "adopted"}, "opted_in": True, "off": False}


# --------------------------------------------------------------------------- the provider and the chain

# @beacon[
#   id=engine-sb@ForkLane,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=U3's lane-3 provider in U2's code-owned slot (contract 1AJIEE §§5.1, 6.1): route() decides lane 3 from P1's select_fork over the ReturnContext once the program is adopted (adoption: its policy's return_loop adopted AND stage 2 live), and answers owned only after the fork_return action durably names this exact watch and return id with its once key; manual_entry() takes an adopted manual self-call's delivered episodes into the same serial lane; step_action() is that action's detached chain to one settled U1 page. No private store, loop or starter.,
# ]
class ForkLane:
    """The fork lane on one board."""

    def __init__(self, switchboard):
        self.sb = switchboard
        self.store: Store = switchboard.store

    # -- the provider (U2's routing child)

    # @beacon[
    #   id=engine-sb@ForkLane.route,
    #   slice_labels=opc-engine,
    #   kind=ast,
    #   comment=The U2 hook's answer (contract 1AJIEE §§6.1–6.2): adoption first (the program's policy return_loop adopted AND stage 2 live, read and recorded) — an unadopted program is lane 2 before any selection, live read or claim; then P1's three signals and 45% condition (all bypasses them), and owned only after _claim's durable row and once key exist — any failure before that leaves U2's lane 2 responsible. The same episode again joins its existing action.,
    # ]
    def route(self, context: dict) -> dict:
        """``{route: owned, action}`` after a durable claim, else ``{route: conductor, reason}``."""
        from conductor_fork_policy import select_fork
        program = context.get("program")
        policy = context.get("policy") if isinstance(context.get("policy"), dict) else {}
        adoption = self._adoption(program, policy)
        if adoption is None:
            return {"route": "conductor", "reason": "The program has not adopted the return loop (its policy's "
                                                    "return_loop: adopted with stage 2 live)."}
        selection = select_fork(self._selection_context(context, adoption, measured=False), policy)
        if not selection.get("eligible") and selection.get("mode") == "heavy" and "unavailable" in selection:
            # only a heavy decision past every earlier gate reads the live base context and output size
            selection = select_fork(self._selection_context(context, adoption, measured=True), policy)
        if not selection.get("eligible"):
            return {"route": "conductor", "reason": selection.get("reason") or "The fork lane did not select it."}
        return self._claim(context, {**selection, "adoption": adoption})

    def _adoption(self, program, policy) -> dict | None:
        """The return loop's adoption, read and recorded: ``adoption`` over the program's own policy mapping and the
        engine's switch for it; an unreadable switch is not adopted."""
        if ADOPTION is not None:
            return ADOPTION(program, policy)
        try:
            switch = self.sb.switch(program)
        except Exception:  # noqa: BLE001 — an unknown switch reads as not adopted, with no refusal
            switch = None
        return adoption(program, policy, switch)

    def _selection_context(self, context: dict, adoption, *, measured: bool) -> dict:
        tenure = context.get("tenure") or {}
        target = context.get("target") or {}
        unread = {"unavailable": "not read: an earlier gate decides first"}
        return {"adopted": adoption is not None, "provider_installed": True,
                "on_return": context.get("on_return"), "job": target.get("job") or "main",
                "context": self._base_context(tenure.get("session")) if measured else unread,
                "output_size": self._output_size(target.get("socket") or target.get("series")) if measured else unread,
                "current": context.get("current") if isinstance(context.get("current"), dict) else {}}

    def _base_context(self, session):
        if not session:
            return {"unavailable": "no current Conductor session is bound"}
        try:
            if BASE_CONTEXT is not None:
                return BASE_CONTEXT(session)
            from .checks import context_of
            fraction, _ = context_of(session)
            return {"fraction": fraction, "basis": "context_of"} if fraction is not None else \
                {"unavailable": "the base's context could not be read"}
        except Exception as error:  # noqa: BLE001 — unavailable is not zero
            return {"unavailable": f"{type(error).__name__}: {error}"[:200]}

    def _output_size(self, handle):
        try:
            return (OUTPUT_SIZE or output_size)(handle)
        except Exception as error:  # noqa: BLE001 — unavailable is not zero
            return {"unavailable": f"{type(error).__name__}: {error}"[:200]}

    def _claim(self, context: dict, selection: dict) -> dict:
        program, rid = context.get("program"), context.get("return_id")
        watch = (context.get("rows") or {}).get("watch")
        if not rid or watch is None:
            return {"route": "conductor", "reason": "This episode has no established return id or watch."}
        got = self._create(program, [{"watch": watch, "return_id": rid}], entry="automatic", context=context,
                           selection=selection)
        return {"route": "owned", "action": got["action"]}

    def _create(self, program, returns: list, *, entry: str, context: dict, selection: dict | None,
                proof=None, delivery=None, generation: int = 1, contexts: list | None = None) -> dict:
        """One handling action per (program, ordered episode ids, handling generation): created with its evidence
        and once key before anything answers owned; the same identity joins."""
        ids = [r["return_id"] for r in returns]
        tag = f"fork:{_core(program)}:{_sha(json.dumps([ids, generation]))[:16]}"
        row = actions.intend(self.store, KIND, event=None, rule=tag, program=program, target=None)
        if row is None:
            existing = self.store.read("SELECT id FROM sb_actions WHERE kind=? AND rule=?", (KIND, tag))
            return {"action": existing[0]["id"], "joined": True}
        tenure = (context or {}).get("tenure") or {}
        policy = (context or {}).get("policy") if isinstance((context or {}).get("policy"), dict) else {}
        batch = policy.get("fork_batch")
        evidence = {"returns": returns, "entry": entry, "generation": generation, "phase": "queued", "attempt": 0,
                    "attempts": [], "adoption": (selection or {}).get("adoption"), "selection": selection,
                    "context": context, "base": {"id": tenure.get("session"), "number": tenure.get("number")},
                    "fork_batch": batch if isinstance(batch, int) and not isinstance(batch, bool) and batch > 0
                    else FORK_BATCH}
        if entry == "manual":
            evidence.update(manual_proof=proof, delivery=delivery, contexts=contexts or [context])
        return_actions.annotate(self.store, row["id"], **evidence)
        return_actions.intend_once(self.store, row)              # the continuation is durable before owned
        if entry == "manual":
            self._repoint(returns, row["id"])
        self._dispatch(program)
        return {"action": row["id"], "joined": False}

    # @beacon[
    #   id=engine-sb@ForkLane.transfer_manual,
    #   slice_labels=opc-engine,
    #   kind=ast,
    #   comment=The engine half of an adopted manual self-call (contract 1AJIEE §6.3): transfer the delivered episodes into one serial handling action with each episode's original ReturnContext reconstructed from its watch and snapshot, its prior instruction and the current policy including fork_batch. Keep the captured manual proof, adoption and exact delivery receipt; join an existing action for the same set and repoint U2's claim. Attempt 1 belongs to the genuine manual door, and a definite failed attempt retries once through the return door.,
    # ]
    def transfer_manual(self, program, returns: list, *, proof: dict, delivery: dict, tenure: dict | None = None,
                        adoption: dict | None = None, policy: dict | None = None) -> dict:
        """Transfer the delivered episodes with their original output, instruction and current policy contexts."""
        lanes, contexts = _lanes(), []
        for ret in returns:
            rows = self.store.read("SELECT * FROM sb_watches WHERE id=?", (ret.get("watch"),))
            if not rows:
                continue
            w = watches.view(rows[0])
            ep = next((e for e in lanes._episode_records(w).values() if e.get("return_id") == ret["return_id"]), None)
            if ep is None:
                continue
            w = lanes._route_watch(self.store, w, {"id": ep.get("route_action")})
            context = lanes._context_map(self.sb, w, ep, ep.get("snapshot") or {}, policy=policy or {})
            context["tenure"] = tenure or context.get("tenure") or {}
            context["previous_job"] = {"reference": context.get("page"),
                                       "basis": "the delivered arm's original U1 instruction"}
            contexts.append(context)
        context = contexts[0] if contexts else {"program": program, "tenure": tenure or {}, "policy": policy or {}}
        got = self._create(program, returns, entry="manual",
                           context=context, contexts=contexts,
                           selection={"adoption": adoption, "reason": "the Conductor's own manual self-call"}
                           if adoption else None, proof=proof, delivery=delivery)
        first = head(self.store, program)
        return {"action": got["action"], "joined": got["joined"],
                "queued_behind": first["id"] if first and first["id"] != got["action"] else None}

    # @beacon[
    #   id=engine-sb@ForkLane.manual_entry,
    #   slice_labels=opc-engine,
    #   kind=ast,
    #   comment=The manual door's engine entry (contract 1AJIEE §6.3), reached through the Switchboard verb: select exactly the episodes delivered to this base's current native wake input; none or an unadopted program answers None and preserves the ordinary manual fork. Otherwise pass the complete policy, captured proof, delivery receipt and adoption to transfer_manual so its packet and fork_batch match the automatic lane.,
    # ]
    def manual_entry(self, program, base, input_id, *, proof: dict, policy_reader, tenure: dict | None = None):
        """Transfer this input's delivered episodes with the full policy, or preserve the ordinary manual fork."""
        returns = delivered_to(self.store, program, base, input_id)
        if not returns:
            return None
        try:
            policy = policy_reader(program)
        except Exception:  # noqa: BLE001 — an unreadable policy is not adopted
            policy = None
        found = self._adoption(program, policy)
        if found is None:
            return None
        got = self.transfer_manual(program, returns, proof=proof, delivery={"session": base, "input_id": input_id},
                                   tenure=tenure, adoption=found, policy=policy)
        return {**got, "returns": [r["return_id"] for r in returns]}

    def manual_record(self, action_id) -> dict:
        """What the manual door's launch carries for the action's current attempt (the arm's fields, read from the
        action itself: a lane-2 delivered watch may be closed, so P2's live-arm resolver cannot see it)."""
        row = _row(self.store, action_id) or {}
        ev = row.get("evidence") or {}
        attempt = int(ev.get("attempt") or 1)
        entry = next((a for a in ev.get("attempts") or [] if a.get("attempt") == attempt), {})
        return {"action": str(action_id), "attempt": attempt, "candidate": entry.get("candidate"),
                "returns": [r["return_id"] for r in ev.get("returns") or []], "program": row.get("program"),
                "packet": self._attempt_packet(ev, attempt)}

    def manual_launched(self, action_id, attempt: int, native_id: str, *, state: str = "launched",
                        why: str | None = None) -> dict:
        """The manual door's receipt for its own launch of ``attempt`` (the captured proof, in its own process):
        ``launching`` before the native start (its preallocated id is the action's from then on), ``launched`` after,
        ``refused`` when the start definitely started nothing. One short write; the chain reads it at its launch."""
        return _merge(self.store, action_id, manual_launch={"attempt": int(attempt), "native_id": str(native_id),
                                                            "state": state, "why": why, "at": time.time()})

    def _repoint(self, returns, action_id) -> None:
        lanes = _lanes()
        for ret in returns:
            rows = self.store.read("SELECT * FROM sb_watches WHERE id=?", (ret.get("watch"),))
            if not rows:
                continue
            for ep in lanes._episode_records(watches.view(rows[0])).values():
                if ep.get("return_id") == ret.get("return_id"):
                    lanes._save_episode(self.store, ret["watch"], {"route_action": ep.get("route_action"),
                                                                  "state": "owned", "owner": {"action": action_id}})

    def _dispatch(self, program) -> None:
        """Spawn the program's head if it was never dispatched; a dead child is U2's settler's to respawn."""
        first = head(self.store, program)
        if first is None:
            return
        ev = first.get("evidence") or {}
        if ev.get("spawn") or ev.get("claim"):
            return
        spawner = (getattr(self.sb, "world", None) or {}).get("spawn_action") or return_actions.spawn
        spawner(self.store, first)

    # -- the proof (a short store transaction over established facts)

    # @beacon[
    #   id=engine-sb@ForkLane.proof,
    #   slice_labels=opc-engine,
    #   kind=ast,
    #   comment=The return proof's store transaction (contract 1AJIEE §§5.1, 6.3): validates the action, its current attempt and that attempt's reserved candidate, binds it once (an identical repeat adopts), and refuses a different candidate as input_conflict; no TTL — a settled action or superseded attempt invalidates by identity. Returns the bound facts with the one-use nonce.,
    # ]
    def proof(self, action_id, attempt: int, candidate: str) -> dict:
        from conductor_fork_policy import ForkPolicyError
        with self.store.write("sb") as tx:
            current = tx.execute("SELECT * FROM sb_actions WHERE id=?", (int(action_id),)).fetchone()
            if current is None or current["kind"] != KIND:
                raise ForkPolicyError("No such return-fork action.", code="missing_source", field="action")
            if current["state"] != "intended":
                raise ForkPolicyError(f"The action is {current['state']}.", code="input_conflict", field="action")
            ev = json.loads(current["evidence"] or "{}")
            entry = next((a for a in ev.get("attempts") or [] if a.get("attempt") == attempt), None)
            if entry is None or ev.get("attempt") != attempt:
                raise ForkPolicyError("That attempt is not the action's current attempt.", code="input_conflict",
                                      field="attempt")
            if entry.get("candidate") != candidate:
                raise ForkPolicyError("A different candidate is reserved for this attempt.", code="input_conflict",
                                      field="candidate")
            entry.setdefault("proof", {"bound_at": time.time(), "candidate": candidate})
            tx.execute("UPDATE sb_actions SET evidence=? WHERE id=?", (json.dumps(ev, sort_keys=True), int(action_id)))
        return {"schema_version": 1, "program": current["program"], "action": str(action_id), "attempt": attempt,
                "candidate": candidate, "returns": [r["return_id"] for r in ev.get("returns") or []],
                "base": ev.get("base"), "nonce": entry.get("nonce")}

    # -- the chain (the detached child)

    async def advance(self, action_id) -> dict:
        """The chain for an async caller: one pass over the action's durable phases, inside its once key."""
        row = _row(self.store, action_id)
        if row is None:
            return {"action": action_id, "did": "no such action"}
        with self.store.once(row["key"]) as act:
            return {"action": action_id, "did": self.step_action(row, act)}

    # @beacon[
    #   id=engine-sb@ForkLane.step_action,
    #   slice_labels=opc-engine,
    #   kind=ast,
    #   comment=The handling action's chain, one durable phase at a time in the detached route child: packet, arm and proof, return fork door, bounded observation of the fork, its registered return page (sb_actions.return_page_ap via fork-register-page) read from the action row, execute_step once, one keyed digest delta, episode settlement (legacy lanes._warm calls at _phase_execute/_settle_returns invoke return_lanes.reconcile_warmth against absent oc_base_warm helpers and swallow the error; slated for deletion, live only on origin/main), and the named or fork_batch wake; the packet is packet_material against the base's recorded inventory; a queued action waits behind its program's head. Definite failures retry once, then go to the base; unknowns keep their identity.,
    # ]
    def step_action(self, row: dict, act, *, now=None) -> str:
        row = _row(self.store, row["id"]) or row
        if row["state"] != "intended":
            return f"fork action {row['id']}: {row['state']}"
        behind = waiting_behind(self.store, row)
        if behind:
            return f"fork action {row['id']}: waits behind fork action {behind}"
        said = []
        for _ in range(12):                    # the phases in order; each either advances once or stops
            phase = (row.get("evidence") or {}).get("phase") or "queued"
            step = getattr(self, f"_phase_{phase}", None)
            if step is None:
                return f"fork action {row['id']}: unknown phase {phase!r}; nothing done"
            got = step(row, act)
            said.append(f"{phase}: {got[1]}")
            row = _row(self.store, row["id"]) or row
            if not got[0] or row["state"] != "intended":
                break
        return f"fork action {row['id']}: " + " · ".join(said)

    def _phase(self, row, phase, **fields) -> None:
        _merge(self.store, row["id"], phase=phase, **fields)

    def _pending(self, row, why, *, owner="child") -> tuple:
        _lanes()._pending(self.store, row, {"why": why}, owner=owner)
        return False, why

    def _phase_queued(self, row, act) -> tuple:
        try:
            packet, witness, inventory = self._packet(row)
        except RequiredSourceGap as gap:
            # §6.4's required-source rule: retain the gap and route the owned failure to the base, never launch a
            # packet that names its own hole and looks complete
            _merge(self.store, row["id"], packet_gap=str(gap)[:400])
            return self._transfer(row, act, f"its packet cannot be assembled: {gap}")
        self._phase(row, "arm", packet=packet, packet_sha256=_sha(packet), attempt=1, packet_witness=witness,
                    base_inventory=inventory, packet_gap=None)
        return True, f"packet assembled ({len(packet)} characters)"

    def _phase_arm(self, row, act) -> tuple:
        ev = row["evidence"]
        attempt = int(ev.get("attempt") or 1)
        attempts = list(ev.get("attempts") or [])
        entry = next((a for a in attempts if a.get("attempt") == attempt), None)
        if entry is None:
            base = ev.get("base") or {}
            facts = self._base_facts(base.get("id"))
            variant, level_why = facts.get("variant"), "inherits the existing fork level"
            manual_variant = (ev.get("manual_proof") or {}).get("variant") if ev.get("entry") == "manual" else None
            if isinstance(manual_variant, str) and manual_variant.strip():
                variant, level_why = manual_variant.strip(), "the Conductor's chosen manual variant"
            else:
                try:
                    from conductor_fork_policy import select_fork_level
                    context = {**(ev.get("context") or {}), "current": (ev.get("context") or {}).get("current") or {}}
                    level = select_fork_level(context, {"model": facts.get("model"), "variant": facts.get("variant"),
                                                        "variants": facts.get("variants") or []})
                    variant, level_why = level.get("variant"), level.get("reason")
                except Exception as error:  # noqa: BLE001 — no supported ladder: the door's own default level
                    variant, level_why = None, f"{type(error).__name__}: {error}"[:200]
            nonce = secrets.token_hex(16)
            entry = {"attempt": attempt, "candidate": f"fork-{row['id']}-{attempt}-{uuid.uuid4().hex[:12]}",
                     "nonce": nonce, "nonce_hash": _sha(nonce), "variant": variant, "level": level_why,
                     "base_facts": {k: facts.get(k) for k in ("generation", "message", "model", "variant")},
                     "reserved_at": time.time(), "native_id": None, "outcome": None}
            attempts.append(entry)
            _merge(self.store, row["id"], attempts=attempts)
        self._write_arm(row, entry, phase="armed")
        self.proof(row["id"], attempt, entry["candidate"])
        self._phase(row, "launch")
        return True, f"attempt {attempt} armed with candidate {entry['candidate']}"

    def _base_facts(self, session) -> dict:
        try:
            if BASE_FACTS is not None:
                return dict(BASE_FACTS(session) or {})
            if str(session or "").startswith("cc-"):
                import oc_claude
                host = oc_claude.connect(require_seats=False, wait=False)
                state = host.call("state", execution_id=oc_claude.exact_id(session), wait=False) or {}
                settings = oc_claude.current_settings(state)
                return {"generation": state.get("generation"), "model": settings.get("model"),
                        "variant": settings.get("effort"), "variants": _variants(settings.get("model"))}
            if str(session or "").startswith("agy-"):
                import oc_agy
                import oc_backend
                host = oc_agy.connect(wait=False)
                state = oc_agy.state(host, oc_agy.exact_id(session) or str(session)) or {}
                model = state.get("model")
                variants = [e["effort"] for _, e in oc_backend._antigravity_entries()
                            if e.get("model") == model and e.get("effort")]
                return {"generation": state.get("generation"), "model": model,
                        "variant": state.get("effort"), "variants": variants or None}
            from oc_client import oc_recent_messages
            messages = oc_recent_messages(session, n=1) or []
            return {"message": (messages[-1] or {}).get("id") if messages else None}
        except Exception as error:  # noqa: BLE001 — the door refuses an arm missing its boundary, visibly
            return {"unavailable": f"{type(error).__name__}: {error}"[:200]}

    def _write_arm(self, row, entry, *, phase) -> None:
        """The arm the doors read (P2's resolver): the return watch body's ``return_fork`` on automatic actions, or
        the action's own evidence on a manual action's automatic retry (attempt >= 2: its lane-2 watch was closed at
        delivery, and manual attempt 1 launches through the manual door, never P2's return door)."""
        ev = (_row(self.store, row["id"]) or row)["evidence"]
        if ev.get("entry") == "manual" and entry["attempt"] == 1:
            return
        base, facts = ev.get("base") or {}, entry.get("base_facts") or {}
        returns = ev.get("returns") or []
        if not returns:
            return
        arm = {"schema_version": 1, "action": str(row["id"]), "phase": phase, "program": row["program"],
               "base": {"id": base.get("id"), "number": base.get("number"), "generation": facts.get("generation"),
                        "message": facts.get("message")},
               "returns": [r["return_id"] for r in returns], "attempt": entry["attempt"],
               "candidate": entry["candidate"], "native_id": None, "variant": entry.get("variant"),
               "nonce_hash": entry.get("nonce_hash"), "packet": self._attempt_packet(ev, entry["attempt"])}
        if ev.get("entry") == "manual":
            _merge(self.store, row["id"], return_fork=arm)
            return
        with self.store.write("sb"):
            watches.update(self.store, returns[0]["watch"], return_fork=arm)

    def _set_arm_phase(self, row, phase) -> None:
        ev = (_row(self.store, row["id"]) or row)["evidence"]
        if ev.get("entry") == "manual":
            arm = ev.get("return_fork")
            if isinstance(arm, dict) and arm.get("action") == str(row["id"]):
                _merge(self.store, row["id"], return_fork={**arm, "phase": phase})
            return
        returns = ev.get("returns") or []
        if not returns:
            return
        with self.store.write("sb"):
            rows = self.store.read("SELECT * FROM sb_watches WHERE id=?", (returns[0]["watch"],))
            arm = watches.view(rows[0]).get("return_fork") if rows else None
            if isinstance(arm, dict) and arm.get("action") == str(row["id"]):
                watches.update(self.store, returns[0]["watch"], return_fork={**arm, "phase": phase})

    def _attempt_packet(self, ev, attempt) -> str:
        packet = ev.get("packet") or ""
        earlier = [a for a in ev.get("attempts") or [] if a.get("attempt", 0) < attempt]
        if not earlier:
            return packet
        lines = ["", "## Earlier attempts on this action (check what they produced before writing)"]
        for a in earlier:
            lines.append(f"- attempt {a['attempt']}: native {a.get('native_id') or 'none'} · {a.get('outcome')} · "
                         f"{a.get('why') or ''} · page {a.get('page') or 'none found'}")
        return packet + "\n".join(lines) + "\n"

    def _launch(self, row) -> dict:
        ev = row.get("evidence") or {}
        attempt = int(ev.get("attempt") or 1)
        if ev.get("entry") == "manual" and attempt == 1:   # §6.3: the captured manual proof, never an armed-return proof
            if LAUNCH_MANUAL is not None:
                return LAUNCH_MANUAL(str(row["id"]), ev.get("manual_proof"), ev.get("delivery"))
            return self._manual_door_launch(ev, attempt)
        # the automatic return, and a manual action's one automatic retry (the base's own call proved one fork only):
        # the engine's armed return proof through P2's return door
        if LAUNCH is not None:
            return LAUNCH(str(row["id"]))
        import oc_seat
        return oc_seat.start_return_conductor_fork(str(row["id"]))

    def _phase_launch(self, row, act) -> tuple:
        import conductor_fork_return as door
        ev = row["evidence"]
        attempt = int(ev.get("attempt") or 1)
        try:
            got = self._launch(row)
        except door.BoundaryMoved as moved:
            return self._rebind(row, attempt, moved)
        except door.Pending as pending:
            if ev.get("entry") == "manual" and attempt == 1:  # the manual door's own call launches it
                return self._pending(row, f"attempt {attempt} waits for its manual door: {pending}")
            self._observe((ev.get("base") or {}).get("id"))   # one bounded look at the base's own turn
            return self._pending(row, f"the base's turn holds attempt {attempt}: {pending}")
        except SystemExit as refused:
            if ev.get("phase") == "launch_unknown":
                return self._pending(row, f"the door cannot settle the unknown launch: {refused}", owner="conductor")
            return self._attempt_done(row, act, attempt, "refused", str(refused))
        except Exception as error:  # noqa: BLE001 — an unknown create/send keeps its identity
            from oc_backend import SeatError
            if isinstance(error, SeatError) and "Nothing started" in str(error) and ev.get("phase") != "launch_unknown":
                return self._attempt_done(row, act, attempt, "refused", str(error))
            return self._unknown_launch(row, attempt, f"{type(error).__name__}: {error}"[:300])
        native = (got or {}).get("execution_id")
        if not native:
            return self._unknown_launch(row, attempt, f"the door returned no native id ({got!r})"[:300])
        self._attempt_update(row, attempt, native_id=native, launched_at=time.time(),
                             adopted=bool((got or {}).get("adopted")))
        self._phase(row, "running")
        return True, f"attempt {attempt} running as {native}"

    _phase_launch_unknown = _phase_launch

    # @beacon[
    #   id=engine-sb@ForkLane._rebind,
    #   slice_labels=opc-engine,
    #   kind=ast,
    #   comment=W10 (contract 1AJIEE §2 inv. 4, §§6.3, 7): the door found the base settled but its completed history past the arm's boundary before any fork was made, so the same attempt is re-armed on the base's current boundary (fresh base facts, the same candidate and nonce, the rebinding logged) and launched again; no attempt is spent. An unreadable or unchanged boundary stays pending, so later fork actions never wait behind a stale boundary.,
    # ]
    def _rebind(self, row, attempt, moved) -> tuple:
        ev = (_row(self.store, row["id"]) or row)["evidence"]
        facts = self._base_facts((ev.get("base") or {}).get("id"))
        entry = next((a for a in ev.get("attempts") or [] if a.get("attempt") == attempt), None)
        old = ((entry or {}).get("base_facts") or {}).get("message")
        if entry is None or not facts.get("message") or facts.get("message") == old:
            return self._pending(row, f"attempt {attempt}'s boundary could not be re-bound yet: {moved}")
        rebinds = list(entry.get("rebinds") or []) + [{"from": old, "to": facts["message"], "at": time.time()}]
        base_facts = {**(entry.get("base_facts") or {}), **{k: facts.get(k) for k in ("generation", "message")
                                                             if facts.get(k) is not None}}
        self._attempt_update(row, attempt, base_facts=base_facts, rebinds=rebinds)
        fresh = next(a for a in (_row(self.store, row["id"]) or row)["evidence"]["attempts"]
                     if a.get("attempt") == attempt)
        self._write_arm(row, fresh, phase="armed")
        return True, f"attempt {attempt} re-armed from boundary {old} to {facts['message']} (no attempt spent)"

    def _manual_door_launch(self, ev, attempt) -> dict:
        """``LAUNCH_MANUAL``'s default: the manual door launches attempt 1 itself, in its own call's process (the base's
        context binding never leaves it and is never stored), and records the native id (``manual_launched``). Until
        then the action waits while that call lives; a call that ended first started nothing, so the base handles it."""
        import conductor_fork_return as door
        launched = ev.get("manual_launch") or {}
        if launched.get("attempt") == attempt and launched.get("state") == "refused":
            raise SystemExit(f"the manual door's start started nothing ({launched.get('why')}); Nothing started")
        if launched.get("attempt") == attempt and launched.get("native_id"):
            # launched, or launching with its outcome unknown: the preallocated id is kept and observed, never replaced
            return {"execution_id": launched["native_id"], "adopted": True}
        witness = (ev.get("manual_proof") or {}).get("door")
        if witness and return_actions.claimant_alive(witness) is True:
            raise door.Pending("the manual door's own call launches this attempt with its captured proof")
        raise SystemExit("the manual fork --self call that captured this proof ended before the action's turn; "
                         "Nothing started")

    def _unknown_launch(self, row, attempt, why) -> tuple:
        self._attempt_update(row, attempt, outcome="unknown", why=why)
        self._phase(row, "launch_unknown")
        ev = row["evidence"]
        ids = ", ".join(r["return_id"] for r in ev.get("returns") or [])
        self._notice(row, f"Conductor fork action {row['id']} for {ids}: attempt {attempt}'s launch is unresolved "
                          f"({why}). Its candidate and owner are kept; nothing was relaunched.",
                     rule=f"fork:{row['id']}:unknown:{attempt}")
        return self._pending(row, f"attempt {attempt}'s launch is unknown: {why}")

    def _attempt_update(self, row, attempt, **fields) -> None:
        ev = (_row(self.store, row["id"]) or row)["evidence"]
        attempts = [({**a, **fields} if a.get("attempt") == attempt else a) for a in ev.get("attempts") or []]
        _merge(self.store, row["id"], attempts=attempts)

    def _observe(self, session) -> dict:
        if not session:
            return {"phase": "unknown", "final": ""}
        if FORK_WAIT is not None:
            return FORK_WAIT(session, FORK_WAIT_S)
        try:
            subprocess.run(["bash", str(LAUNCHER), "seat", "wait", str(session), "--max", str(FORK_WAIT_S)],
                           capture_output=True, text=True, timeout=FORK_WAIT_S + 120)
        except Exception:  # noqa: BLE001 — the observation's own end; the turn read below decides
            pass
        try:
            import seat_turn
            lanes = _lanes()
            turn = (lanes.TURN_END or seat_turn.turn_end)(str(session))   # the one public reader, U2's seam honoured
        except Exception as error:  # noqa: BLE001
            return {"phase": "unknown", "final": "", "why": f"{type(error).__name__}"}
        phase = seat_turn.ended_class(turn.phase) or "unknown"
        if phase == "live":
            phase = "running"                            # a live phase is still a running fork here
        return {"phase": phase, "final": "\n".join(lanes._final_messages(turn, str(session))[-1:])}   # its own reply

    def _calls(self, session):
        try:
            return (FORK_CALLS or fork_calls)(session)
        except Exception:  # noqa: BLE001 — an unreadable join is a gap, never a zero
            return None

    def _phase_running(self, row, act) -> tuple:
        ev = row["evidence"]
        attempt = int(ev.get("attempt") or 1)
        entry = next((a for a in ev.get("attempts") or [] if a.get("attempt") == attempt), {})
        native = entry.get("native_id")
        seen = self._observe(native)
        if seen.get("phase") in ("running", "unknown"):
            return self._pending(row, f"attempt {attempt} ({native}) is {seen.get('phase')}; observed again later")
        calls = self._calls(native)
        self._attempt_update(row, attempt, call_ids=calls, call_ids_gap=None if calls is not None else
                             "unavailable: no paid-call join was read for this fork")
        fresh = _row(self.store, row["id"]) or row
        registered = fresh.get("return_page_ap")
        if seen.get("phase") == "ended" and registered:
            page_attempt = fresh.get("return_page_attempt") or attempt
            self._phase(row, "page", page=registered, page_attempt=page_attempt)
            return True, f"attempt {attempt} registered {registered}"
        why = "the fork ended without registering its return page via fork-register-page" if seen.get("phase") == "ended" else \
            f"the fork's turn {seen.get('phase')}: {(seen.get('final') or '').strip()[:160]}"
        return self._attempt_done(row, act, attempt, "failed", why)

    def _find_page(self, program, action_id, attempt):
        """A page this attempt landed without announcing it (contract §6.5: adopted, never judged again): each
        candidate the program's search names is read and validated as this action's, attempt's and returns' page by
        ``_validate_page`` (U1's parser); the first that holds. A failed search finds nothing."""
        if FIND_PAGE is not None:
            return FIND_PAGE(program, str(action_id), attempt)
        row = _row(self.store, action_id)
        try:
            candidates = landed_pages(program, action_id)
        except Exception:  # noqa: BLE001 — nothing found: the retry's packet still tells the fork to check
            return None
        for page in candidates:
            try:
                self._validate_page(row, page, attempt)
            except Exception:  # noqa: BLE001 — another action's, attempt's or a malformed page
                continue
            return page
        return None

    def _attempt_done(self, row, act, attempt, outcome, why) -> tuple:
        """A definite end without a usable page: adopt a page it already landed, else the one retry, else the base."""
        self._attempt_update(row, attempt, outcome=outcome, why=" ".join(str(why).split())[:400])
        self._set_arm_phase(row, "superseded")
        if outcome != "refused":
            landed = self._find_page(row["program"], row["id"], attempt)
            if landed:
                self._attempt_update(row, attempt, page=landed)
                self._phase(row, "page", page=landed, page_attempt=attempt)
                return True, f"attempt {attempt} had already landed {landed}: adopted"
        if outcome == "failed" and attempt < ATTEMPTS:
            self._phase(row, "arm", attempt=attempt + 1)
            return True, f"attempt {attempt} failed ({why}); the one automatic retry is armed"
        return self._transfer(row, act, f"attempt {attempt} {outcome}: {why}")

    def _phase_page(self, row, act) -> tuple:
        ev = row["evidence"]
        page = ev.get("page")
        attempt = int(ev.get("page_attempt") or ev.get("attempt") or 1)
        try:
            control = self._validate_page(row, page, attempt)
        except Exception as error:  # noqa: BLE001 — a page that is not this action's is no usable page
            return self._attempt_done(row, act, attempt, "failed", f"{page} is not a usable page: {error}"[:300])
        self._phase(row, "execute", control=control)
        return True, f"{page} validated"

    # @beacon[
    #   id=engine-sb@ForkLane._validate_page,
    #   slice_labels=opc-engine,
    #   kind=ast,
    #   comment=A fork page belongs to its action (contract 1AJIEE §6.4): U1's own parse_return_page over the six sections and the unchanged run envelope, producer fork with this base, and the one conductor_fork_return mapping inside Decided read by U1's own _record — the same action, attempt and ordered returns, a named wake, a question only for manager or dan. Nothing is re-parsed by a second grammar.,
    # ]
    def _validate_page(self, row, page, attempt) -> dict:
        import conductor_bookkeeping as bookkeeping
        if not page:
            raise ValueError("no page is named")
        note = _lanes()._note(self.sb, page)
        parsed = bookkeeping.parse_return_page(note, page)
        control = bookkeeping._record(parsed["sections"]["Decided"], "conductor_fork_return", required=True)
        ev = row["evidence"]
        ids = [r["return_id"] for r in ev.get("returns") or []]
        producer = parsed["run"]["producer"]
        if producer.get("kind") != "fork" or producer.get("base_session") != (ev.get("base") or {}).get("id"):
            raise ValueError("its producer is not a fork of this action's base")
        if control.get("schema_version") != 1 or str(control.get("action")) != str(row["id"]):
            raise ValueError("its conductor_fork_return names another action")
        if control.get("attempt") != attempt or list(control.get("returns") or []) != ids:
            raise ValueError("its conductor_fork_return names another attempt or return set")
        if control.get("wake") not in WAKES:
            raise ValueError(f"its wake {control.get('wake')!r} is not one of {', '.join(WAKES)}")
        question = control.get("question")
        if control["wake"] in ("manager", "dan"):
            if not (isinstance(question, dict) and isinstance(question.get("text"), str)
                    and isinstance(question.get("recommendation"), str)
                    and isinstance(question.get("evidence"), list)):
                raise ValueError("a manager or dan wake needs its question's text, recommendation and evidence")
        elif question is not None:
            raise ValueError("only a manager or dan wake carries a question")
        decided = re.sub(r"```[\s\S]*?```", "", parsed["sections"]["Decided"])
        return {**control, "page": page, "operation_id": parsed["run"]["id"], "producer": producer,
                "decided": " ".join(decided.split())[:400]}

    def _run_operation(self, page):
        if RUN_OPERATION is not None:
            return RUN_OPERATION(page)
        return _lanes()._invoke_operation(self.store, page, {})

    def _phase_execute(self, row, act) -> tuple:
        lanes = _lanes()
        ev = row["evidence"]
        page = ev.get("page")
        runs = int(ev.get("executions") or 0) + 1
        try:
            receipt = self._run_operation(page)
        except ProgNotMigrated:                     # the typed gate itself: fail closed, no write, no retry
            raise
        except Exception as error:  # noqa: BLE001 — that operation is resumed, never replaced
            receipt = {"outcome": "unknown", "error": f"{type(error).__name__}: {error}"[:300]}
        if isinstance(receipt, dict) and receipt.get("code") == "bookkeeping_migration_pending":
            raise ProgNotMigrated(str(receipt.get("error") or "bookkeeping_migration_pending"))
        _merge(self.store, row["id"], executions=runs)
        reference = lanes._receipt_line(receipt)
        starts = (receipt or {}).get("starts") or {} if isinstance(receipt, dict) else {}
        lanes._finish_page_jobs(self.store, {**row, "rule": f"fork:{row['id']}"}, act,
                                self._start_rows(row, starts, receipt), receipt, program=row["program"])
        started = sorted(str(r.get("target")) for r in starts.values()
                         if isinstance(r, dict) and r.get("status") == "running" and r.get("target"))
        _merge(self.store, row["id"], operation_receipt=reference, started=started,
               operation_error=(receipt or {}).get("error") if isinstance(receipt, dict) else None,
               watches_armed=((receipt or {}).get("waits") or {}).get("watches") if isinstance(receipt, dict) else None)
        lanes._warm(self.sb, row["program"])   # §6.10: the page's newly armed watches retain the base (U2's claims)
        if reference.get("outcome") == "completed":
            self._phase(row, "delta")
            return True, f"U1 completed {reference.get('operation')}; started {started or 'nothing'}"
        if runs < 2:
            return self._pending(row, f"U1's operation for {page} is {reference.get('outcome')}; resumed next")
        ids = ", ".join(r["return_id"] for r in ev.get("returns") or [])
        return self._transfer(row, act, f"its page {page} is valid, but U1's operation {reference.get('operation')} "
                                        f"is {reference.get('outcome')} after resuming (receipt "
                                        f"{json.dumps(reference, sort_keys=True)}; started {started or 'nothing'})",
                              keep_page=True, ids=ids)

    def _start_rows(self, row, starts: dict, receipt) -> list[dict]:
        """Each PAGE job's ``start_seat`` row for the engine's start counter, intended before it is finished from U1's
        receipt and targeted at the job's socket, as U2's ``page_action`` does — never at the worker's session, whose
        return watch would take the row's ``action.done`` for a completion."""
        sockets = ((receipt or {}).get("produce") or {}).get("sockets") or {} if isinstance(receipt, dict) else {}
        out = []
        for job in sorted(starts):
            tag = f"fork:{row['id']}:{job}"
            start = actions.intend(self.store, "start_seat", event=None, rule=tag, program=row["program"],
                                   target=str(sockets.get(job) or job))
            if start is not None:
                return_actions.intend_once(self.store, start)
            found = self.store.read("SELECT id, key FROM sb_actions WHERE kind='start_seat' AND rule=?", (tag,))
            if found:
                out.append({"job": job, "start": found[0]["key"], "row_id": found[0]["id"]})
        return out

    def _phase_delta(self, row, act) -> tuple:
        delta = self._publish_delta(row)
        self._phase(row, "settle", delta_id=delta)
        return True, f"delta {delta} queued"

    def _publish_delta(self, row) -> int:
        """The one mechanical delta (contract §6.6): page, operation, decided clauses, starts and the wake."""
        ev = (_row(self.store, row["id"]) or row)["evidence"]
        control = ev.get("control") or {}
        ref = ev.get("operation_receipt") or {}
        ids = ", ".join(r["return_id"] for r in ev.get("returns") or [])
        line = (f"Conductor fork page {control.get('page')} (action {row['id']}, attempt {control.get('attempt')}) "
                f"handled {ids}: {control.get('decided')} U1 {ref.get('outcome')} under {ref.get('operation')}; "
                f"started {', '.join(ev.get('started') or []) or 'nothing'}; wake {control.get('wake')}.")
        return return_lanes._queue_note(self.sb, row["program"], line, key=f"fork:{row['id']}:delta")

    def _phase_settle(self, row, act) -> tuple:
        """Release handling serialization after the page and its episodes settle, not after wake delivery."""
        self._settle_returns(row, handler="fork")
        self._phase(row, "wake")
        self._dispatch(row["program"])
        return True, "its returns are settled"

    def _settle_returns(self, row, *, handler: str, wake=None) -> None:
        """Each owned episode settles once: handled, its §6.12 value (fork or the base's receipt) with the action's
        whole fork cost (``fork_cost_fields``: entry, every attempt and the call-id union, on a base fallback too),
        its watch's closure decided by U2's own rule. A hand-back's base identity is the wake row's receipt, or the
        Door's receipt ``_resume_notice`` reconciled after a restart (``_door_receipt``)."""
        lanes = _lanes()
        ev = (_row(self.store, row["id"]) or row)["evidence"]
        attempt = int((ev.get("control") or {}).get("attempt") or ev.get("attempt") or 1)
        entry = next((a for a in ev.get("attempts") or [] if a.get("attempt") == attempt), {})
        costs = fork_cost_fields(ev)
        self._set_arm_phase(row, "settled")
        now = time.time()
        for ret in ev.get("returns") or []:
            rows = self.store.read("SELECT * FROM sb_watches WHERE id=?", (ret.get("watch"),))
            if not rows:
                continue
            w = watches.view(rows[0])
            ep = next((e for e in lanes._episode_records(w).values() if e.get("return_id") == ret.get("return_id")),
                      None)
            if ep is None or ep.get("state") == "handled":
                continue
            view = lanes._route_watch(self.store, w, {"id": ep.get("route_action")})
            if handler == "fork":
                updates = {"fork_session": entry.get("native_id"), "base_session": (ev.get("base") or {}).get("id"),
                           **costs}
                patch = lanes._observe_patch(view, ep, "fork", handled_at=now, updates=updates, now=now)
                lanes._save_episode(self.store, w["id"], {"route_action": ep.get("route_action"),
                                                         "owner": {"action": row["id"]}, **patch})
            else:
                # the base fallback keeps the same episode and every attempt's cost beside the base's own receipt
                obs = ep.get("observation") or {}
                costed = {**ep, "observation": {**obs, "value": {**(obs.get("value") or {}), **costs}}}
                lanes._observe_receipt(self.store, view, costed, wake=(wake or {}).get("wake"),
                                       receipt=_door_receipt(wake), now=now)
            lanes._finish_delivery(self.store, view, ep, now=now, handled_at=now)
        lanes.publish_observations(self.store, row["program"])
        lanes._warm(self.sb, row["program"], now=now)   # §6.10: U2's one reconciler; a closed watch's claim released

    def _phase_wake(self, row, act) -> tuple:
        """Reconcile an existing wake regardless of later digest delivery; an unsent batch still follows the count."""
        ev = row["evidence"]
        control = ev.get("control") or {}
        named = control.get("wake") or "none"
        pending = [q for q in digest.queued(self.store, row["program"])
                   if str(q.get("source_key") or "").startswith("fork:") and str(q["source_key"]).endswith(":delta")]
        batch = int(ev.get("fork_batch") or FORK_BATCH)
        wake = ev.get("wake") or {}
        # A wake intended before this code was loaded still owns its native identity, even if another real
        # delivery has taken all deltas meanwhile. It must be reconciled, never silently abandoned.
        existing = self.store.read("SELECT id FROM sb_actions WHERE key=?",
                                   (actions.key_of("wake", None, rule=f"fork:{row['id']}:wake"),))
        route = named if named != "none" else ("batch" if existing or len(pending) >= batch else "none")
        if route == "none":
            return self._finish(row, act, "done", wake={"route": "none", "pending": len(pending), "batch": batch})
        text = (wake.get("text") if existing else None) or self._wake_text(row, route, control, len(pending), batch)
        wake = {**wake, "route": route, "text": text}
        _merge(self.store, row["id"], wake=wake)        # durable before a send whose reply may be lost
        got = self._notice(row, text, rule=f"fork:{row['id']}:wake")
        if "delivered" not in got:
            _merge(self.store, row["id"], wake={**wake, "held": got.get("held") or got.get("refused"),
                                               "why": got.get("why")})
            return self._pending(row, f"its {route} wake is held: {got.get('why')}")
        return self._finish(row, act, "done", wake={"route": route, "delivered": got.get("delivered")})

    def _wake_text(self, row, route, control, pending, batch) -> str:
        page = control.get("page")
        if route == "batch":
            return (f"{pending} Conductor fork pages are settled and waiting for you (fork_batch {batch}); their "
                    "decisions and starts are queued below. Read them before your next page.")
        question = control.get("question") or {}
        words = {"halt": "asks to halt", "manager": "has a question for the Manager", "dan": "has a question for Dan",
                 "unit": "reached a unit boundary", "wave": "reached a wave boundary"}[route]
        text = f"Conductor fork page {page} (action {row['id']}) {words} ({route} wake)."
        if question:
            text += (f" Question: {question.get('text')} Recommendation: {question.get('recommendation')}. "
                     f"Evidence: {', '.join(question.get('evidence') or [])}.")
        return text

    def _notice(self, row, text, *, rule) -> dict:
        lanes = _lanes()
        try:
            return lanes._resume_notice(self.sb, self.store, row, row["program"], text, event=None, rule=rule)
        except Exception as error:  # noqa: BLE001 — held, never a false delivery
            return {"held": "unknown", "why": f"{type(error).__name__}: {error}"[:200]}

    def _transfer(self, row, act, why, *, keep_page=False, ids=None) -> tuple:
        """The base handles it (contract §6.5): one notice with the return and the exact failure, then the
        episodes are the base's and the program's slot is free; never a third attempt or a replacement fork."""
        ev = (_row(self.store, row["id"]) or row)["evidence"]
        ids = ids or ", ".join(r["return_id"] for r in ev.get("returns") or [])
        tried = "; ".join(f"attempt {a['attempt']} {a.get('native_id') or 'not launched'}: {a.get('outcome')}"
                          for a in ev.get("attempts") or [])
        text = (f"Conductor fork action {row['id']} hands {ids} back to you: {why}. Attempts: {tried or 'none'}. "
                "Nothing was relaunched; the return is yours.")
        got = self._notice(row, text, rule=f"fork:{row['id']}:transfer")
        if "delivered" not in got:
            _merge(self.store, row["id"], transfer={"why": why, "held": got.get("held"), "notice": got.get("why")})
            return self._pending(row, f"its hand-back is held: {got.get('why')}")
        self._settle_returns(row, handler="Conductor", wake=got)
        return self._finish(row, act, "failed", transfer={"why": why, "delivered": got.get("delivered"),
                                                          "page_kept": keep_page})

    def _finish(self, row, act, state, **fields) -> tuple:
        evidence = _merge(self.store, row["id"], phase="settled" if state == "done" else "handed_back", **fields)
        evidence.pop("continuation", None)
        if act is not None and act.outcome is None:
            act.done(state, {"phase": evidence.get("phase")})
        actions.finish(self.store, _row(self.store, row["id"]) or row, state,
                       receipt={k: fields[k] for k in fields}, evidence=evidence)
        self._dispatch(row["program"])               # the next queued return's head, if any
        return False, f"{state}"

    # -- the packet (contract §6.4 items 2–6; P2's door adds items 1 and 7)

    def _base_inventory(self, program, base, context) -> dict | None:
        """What the base is recorded to hold (contract §6.7): the startup inventory the ReturnContext carries for
        this base, else the newest of this base's U3 records — its startup record (``record_base_inventory``, from
        ``oc.sh conductor_loads summary --record``) or the inventory an earlier fork action of it used, unchanged; a
        fork's reads never become its base's inventory. None: unrecorded, so nothing is presumed resident."""
        if BASE_INVENTORY is not None:
            return BASE_INVENTORY(program, base)
        supplied = (context or {}).get("base_inventory")
        if isinstance(supplied, dict) and supplied.get("base") == base and supplied.get("entries") is not None:
            return supplied
        core = _core(program)
        for r in self.store.read("SELECT id, program FROM sb_actions WHERE kind=? ORDER BY id DESC", (KIND,)):
            if _core(r["program"]) != core:
                continue
            ev = (_row(self.store, r["id"]) or {}).get("evidence") or {}
            held = ev.get("base_inventory")
            if (ev.get("base") or {}).get("id") == base and isinstance(held, dict) and held.get("entries") is not None:
                return held
        return None

    def _live_relay(self, program) -> bool:
        """§6.7's running_relay selector: a live (not closed) return watch of this program targets a relay or a
        series leg; completed history does not select it."""
        core = _core(program)
        for w in watches.live(self.store):
            target = w.get("return_target") or {}
            if (_core(w.get("program")) == core and w.get("state") != "closed"
                    and str(target.get("kind") or "") in ("relay", "series", "series_leg")):
                return True
        return False

    def _material_context(self, program, context: dict) -> dict:
        """``MATERIAL``'s default: U1's recorded pointers and every selected source read whole, read-only."""
        import conductor_loads as loads

        async def go():
            if WORKFLOWY is not None:
                client = WORKFLOWY()
            else:
                from oc_seal import SealClient
                client = SealClient()
            async with client as wf:
                pointers = await loads.program_pointers(program, wf, base=context.get("base"))
                merged = {**pointers, **context}
                docs = await loads.read_documents(loads.material_handles(merged, loads.load_manifest()), wf)
                return merged, docs
        merged, docs = asyncio.run(go())
        files = loads.read_files(merged, loads.load_manifest(), Path(__file__).resolve().parents[3])
        return {**merged, "sources": {**docs, **files}}

    def _material(self, row, ev) -> tuple:
        """§6.4 items 3, 4 (standing) and 6 through P4's ``packet_material``: → (material, inventory) or raises."""
        import conductor_loads as loads
        context = ev.get("context") or {}
        target = context.get("target") or {}
        base = (ev.get("base") or {}).get("id")
        act = {"program": row["program"], "base": base, "on_return": context.get("on_return"),
               "job": target.get("job") or "main", "wake": context.get("wake") or "return",
               "seats": [s for s in (target.get("role"), target.get("stands_for")) if isinstance(s, str)],
               "current": context.get("current") if isinstance(context.get("current"), dict) else {},
               "target_kind": target.get("kind"), "live_relay": self._live_relay(row["program"])}
        manifest = loads.load_manifest()
        inventory = self._base_inventory(row["program"], base, context)
        pages = {r["handle"] for r in manifest["sources"] if r["id"] in manifest["choices"]["init_model"]["one_of"]}
        chosen = [e.get("handle") for e in (inventory or {}).get("entries") or [] if e.get("handle") in pages]
        if len(chosen) == 1:                      # the base's own INIT model-rule result, as recorded; never a guess
            act["init_model_page"] = chosen[0]
        material_context = (MATERIAL or self._material_context)(row["program"], act)
        return loads.packet_material(material_context, manifest, base_inventory=inventory), inventory

    def _state(self, program) -> dict:
        if STATE_READER is not None:
            return STATE_READER(program)

        async def go():
            from conductor_bookkeeping import BookkeepingRuntime, _light_context
            from oc_seal import SealClient as Workflowy
            async with Workflowy() as wf:
                runtime = BookkeepingRuntime(wf)
                runtime.engine_authority = True   # the O(1) SQLite read, never the retired inventory seam
                found = await _light_context(program, runtime)
            state = found.get("state") or {}
            return {"handle": state.get("handle"), "note": state.get("note") or found["root"].get("note")}
        return asyncio.run(go())

    def _contexts(self, ev) -> list:
        """The action's ReturnContexts in order (§6.4 item 2): ``evidence.contexts`` when the action carries one per
        return (an adopted manual self-call's transferred returns, U2U3-L8), else the one ``evidence.context``."""
        contexts = ev.get("contexts")
        if isinstance(contexts, list) and contexts:
            return [context if isinstance(context, dict) else {} for context in contexts]
        return [ev.get("context") if isinstance(ev.get("context"), dict) else {}]

    def _packet_sources(self, ev) -> list:
        """§6.4 item 2: each return's current output, with its report-detail children, in source order.

        Each context's ``target`` names its output (its socket, else its series). The note is sliced at its current
        Result/PARTIAL/Continuation boundary by the shared landing reader, so a preserved instruction prompt is never
        passed off as new output; an output two returns share is carried once. Each entry carries one
        ``conductor_loads``-shaped span (identity, digest, revision, line boundary, text) and its children's spans.
        Anything that cannot be obtained raises ``RequiredSourceGap``."""
        from oc_landing import read_landing
        contexts = self._contexts(ev)
        returns = ev.get("returns") or []
        if isinstance(ev.get("contexts"), list) and ev["contexts"] and len(contexts) != len(returns):
            raise RequiredSourceGap(f"{len(returns)} return(s) name {len(contexts)} context(s): a return's output is "
                                    "not named")
        order, found = [], {}
        for index, context in enumerate(contexts):
            target = context.get("target") or {}
            handle = target.get("socket") or target.get("series")
            if not isinstance(handle, str) or not handle.strip():
                raise RequiredSourceGap(f"return {index + 1} names no output handle")
            handle = handle.strip()
            if handle in found:
                found[handle]["returns"].append(index + 1)
                continue
            found[handle] = {"handle": handle, "returns": [index + 1], "page": context.get("page")}
            order.append(found[handle])
        documents = self._documents([item["handle"] for item in order])
        for item in order:
            document = documents.get(item["handle"])
            note = document.get("text") if isinstance(document, dict) else ""
            if not isinstance(note, str) or not note.strip():
                raise RequiredSourceGap(f"its output {item['handle']} could not be read")
            landing = read_landing(note)
            if landing.line is None:
                raise RequiredSourceGap(f"its output {item['handle']} has no current Result, PARTIAL or Continuation; "
                                        "its preserved prompt is not new output")
            lines = _note_lines(note)
            state = {"result": "Result", "partial": "PARTIAL", "none": "Continuation"}[landing.state]
            item["span"] = {"source": item["handle"], "source_digest": _sha(note),
                            "revision_or_modified": document.get("revision_or_modified"),
                            "start_line": landing.line + 1, "end_line": len(lines),
                            "selector": {"kind": f"return {'+'.join(str(n) for n in item['returns'])} · "
                                                 f"current {state}"},
                            "text": "\n".join(lines[landing.line:])}
            item["children"] = self._report_details(item["handle"])
        return order

    def _report_details(self, handle) -> list:
        """The output's report-detail children in source order, each as a whole-note span with its own handle, title,
        revision and digest. The inventory is itself a required source: an unreadable one is a gap, never an empty
        list."""
        rows = self._children(handle)
        documents = self._documents([row["handle"] for row in rows])
        spans = []
        for row in rows:
            document = documents.get(row["handle"])
            if not isinstance(document, dict):
                raise RequiredSourceGap(f"its report-detail child {row['handle']} could not be read")
            note = document.get("text") if isinstance(document.get("text"), str) else ""
            lines = _note_lines(note)
            spans.append({"source": row["handle"], "source_digest": _sha(note),
                          "revision_or_modified": document.get("revision_or_modified"),
                          "start_line": 1, "end_line": max(len(lines), 1),
                          "selector": {"kind": "report detail", "heading": row["title"]},
                          "text": "\n".join(lines)})
        return spans

    def _documents(self, handles) -> dict:
        """Whole live notes with their revision witnesses (``conductor_loads.point_document`` over the same
        ``anchor.point.read`` the material uses) → ``{handle: record}``; a record is None when the read failed.
        Without a Workflowy client the packet's own note reader supplies the text and no revision witness."""
        import conductor_loads as loads
        wanted = [handle for handle in dict.fromkeys(handles) if isinstance(handle, str) and handle]
        found = {}
        if wanted:
            try:
                async def go():
                    if WORKFLOWY is not None:
                        client = WORKFLOWY()
                    else:
                        from oc_seal import SealClient
                        client = SealClient()
                    async with client as wf:
                        return {handle: loads.point_document(await wf.call(
                            "anchor", "point.read", {"node_handle": handle, "max_lines": 0,
                                                     "with_line_numbers": False}), handle)
                                for handle in wanted}
                found = asyncio.run(go())
            except Exception:  # noqa: BLE001 — no client here: the note reader below reads the same text
                found = {}
        for handle in wanted:
            if not isinstance(found.get(handle), dict):
                try:
                    note = _lanes()._note(self.sb, handle)
                except Exception:  # noqa: BLE001 — unreadable and an acknowledged empty note are different facts
                    note = None
                found[handle] = ({"identity": handle, "text": note, "revision_or_modified": None}
                                 if isinstance(note, str) else None)
        return found

    def _children(self, handle) -> list:
        """A node's direct children in source order as ``[{"handle", "title"}]``, through the client's own children
        reader. An inventory that cannot be read is a required-source gap, never an empty list."""
        if CHILDREN is not None:
            try:
                return [{"handle": str(row["handle"]), "title": str(row.get("title") or "")}
                        for row in CHILDREN(handle) or [] if isinstance(row, dict) and row.get("handle")]
            except Exception as error:  # noqa: BLE001 — its report detail is unobtainable: the action hands back
                raise RequiredSourceGap(f"its report-detail children at {handle} could not be listed "
                                        f"({type(error).__name__}: {error})") from None
        try:
            async def go():
                if WORKFLOWY is not None:
                    client = WORKFLOWY()
                else:
                    from oc_seal import SealClient
                    client = SealClient()
                async with client as wf:
                    return await wf.children(handle)
            rows = asyncio.run(go())
        except Exception as error:  # noqa: BLE001 — its report detail is unobtainable: the action hands back
            raise RequiredSourceGap(f"its report-detail children at {handle} could not be listed "
                                    f"({type(error).__name__}: {error})") from None
        out = []
        for row in rows or []:
            name = str((row or {}).get("name") or "")
            found = _lanes()._ap_of(name) or (row or {}).get("uuid")
            if found:
                title = re.sub(r"^(?:\[name: not editable\]\s*)?(?:\[ap:[A-Za-z0-9]+\]\s*)?", "", name).strip()
                out.append({"handle": str(found), "title": title or name})
        return out

    @staticmethod
    def _source_witness(span) -> dict:
        """One packet source's exact witness: identity, digest, revision and line boundary."""
        return {key: span.get(key) for key in ("source", "source_digest", "revision_or_modified", "start_line",
                                               "end_line")}

    # @beacon[
    #   id=engine-sb@ForkLane._packet,
    #   slice_labels=opc-engine,
    #   kind=ast,
    #   comment=The fork's packet, assembled once per action (contract 1AJIEE §6.4): each return's current Result/PARTIAL/Continuation, never its preserved prompt, followed by its report-detail children and exact source witnesses. Carry the material projection's baton or U1's whole state when that projection lacks it, the untaken digest, standing-source changes, prior jobs and act chunk. Only an unobtainable required source raises RequiredSourceGap and hands the action to the base; missing act material keeps its focused self-fetch backstop.,
    # ]
    def _packet(self, row) -> tuple:
        """The stored packet (§6.4 items 2–6) → (text, packet witness, the base inventory it was assembled against).

        The returns are each context's output at its current report boundary with its report-detail children; the
        baton is P4's material or U1's whole state, including when the material projection lacks its state source.
        A required return or baton that cannot be obtained raises
        ``RequiredSourceGap`` (``_phase_queued`` hands the return to the base); a missing act chunk keeps the focused
        self-fetch backstop."""
        import conductor_bookkeeping as bookkeeping
        import conductor_loads as loads
        ev = row["evidence"]
        sources = self._packet_sources(ev)
        program = row["program"]
        ids = [r["return_id"] for r in ev.get("returns") or []]
        base = ev.get("base") or {}
        out = [f"# Return packet · fork action {row['id']} · {program}",
               f"Returns, in order: {', '.join(ids)}. Base: {base.get('id')} (Conductor -{base.get('number')}). "
               f"Entry: {ev.get('entry')}. Selection: {(ev.get('selection') or {}).get('reason') or 'manual'}.", ""]
        out.append("## The return")
        out += [loads._render([item["span"], *item["children"]]) for item in sources]
        try:
            material, inventory = self._material(row, ev)
            if (material.get("baton") or {}).get("state") == "unavailable":
                raise RequiredSourceGap("the material projection names no current baton")
        except Exception as error:  # noqa: BLE001 — a named gap; U1's whole baton and the backstop still go
            material, inventory = None, None
            material_gap = f"{type(error).__name__}: {error}"[:300]
        out += ["", "## The current baton (whole)"]
        if material is not None:
            out.append(material["sections"]["The current baton (whole)"])
        else:
            try:
                state = self._state(program)
            except Exception as error:  # noqa: BLE001 — a required source: the base handles the return
                raise RequiredSourceGap(f"the current baton could not be read ({type(error).__name__}: {error})") \
                    from None
            note = state.get("note") if isinstance(state, dict) else None
            if not isinstance(note, str) or not note.strip():
                raise RequiredSourceGap("the current baton could not be read: U1 names no current state note")
            out += [f"State {state.get('handle')} · sha256 {_sha(note)}", note]
        out += ["", "## Pending decisions since the base's last accepted delivery (read here; not taken)"]
        queued = digest.queued(self.store, program)
        out += [f"- {q.get('source_key') or q['id']}: {q['text']}" for q in queued] or ["- none"]
        if material is not None:
            title = "Standing sources since your base's recorded inventory"
            out += ["", f"## {title}", material["sections"][title]]
        out += ["", "## The previous job on this thread"]
        pages = list(dict.fromkeys(page for page in (c.get("page") for c in self._contexts(ev))
                                   if isinstance(page, str) and page.strip()))
        if pages:
            for page in pages:
                note = self._read(page)
                try:
                    section = bookkeeping.parse_return_page(note, page)["sections"]["For the next seat"]
                    out += [f"From {page} · sha256 {_sha(note)}", section]
                except Exception as error:  # noqa: BLE001 — its handle is named; never an invented precedent
                    out.append(f"(its instruction at {page} could not be read as a U1 page: {type(error).__name__}; "
                               f"read {page} directly)")
        else:
            out.append("(no previous job is named for this thread)")
        required = {"returns": [self._source_witness(item["span"]) for item in sources],
                    "report_details": [self._source_witness(span) for item in sources for span in item["children"]]}
        if material is not None:
            title = "The act's mechanical material (§6.8)"
            out += ["", f"## {title}", material["sections"][title]]
            witness = {**material["witness"], **required}
        else:
            out += ["", "## The act's mechanical material (§6.8)",
                    f"Not assembled ({material_gap}): read what the act needs as INDEX directs (the focused "
                    "self-fetch backstop); nothing is presumed resident."]
            witness = {"unavailable": material_gap, **required}
        return "\n".join(out) + "\n", witness, inventory

    def _read(self, handle) -> str:
        try:
            return _lanes()._note(self.sb, str(handle)) or ""
        except Exception:  # noqa: BLE001 — its caller names the gap
            return ""
