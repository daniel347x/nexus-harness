"""The keeper (spec [ap:D0GOY0] §5): the engine's one loop, one process, one pass every five seconds.

What a caller learns: ``Keeper(store).run_pass(now)`` runs one pass and returns what it did (``pass`` is a Python
keyword, hence ``run_pass``); ``run()`` loops passes every five seconds. Commands: ``oc.sh engine pass · run · status ·
install`` (``scripts/oc_engine.py``); the system unit ``scripts/systemd/oc-engine.service`` keeps ``run`` alive.

What it hides: the cadence and the order of a pass, each step complete in itself and idempotent, so a crashed pass is
simply run again:

0. **The delivery table** (``policy.load``): the one this process read at its first pass, never read again while it
   runs (a changed table takes effect at the keeper's restart). One it could not read is this pass's error under
   ``health.TABLE``, written with both heartbeats, so ``oc.sh engine status`` shows it and ``oc.sh engine check`` tells
   the primary; meanwhile every message it classes rides the batch (the doubt rule).
1. **Settle intents** (``store.intents_pending()``): an intent left with no outcome a minute ago or more is
   settled through the Switchboard when its typed ``owner_module`` is ``sb``; any other row is reported as an
   unexpected non-``sb`` pending intent and never resent (``Door.settle`` is retired). One bounded indexed check
   also recovers an ``sb_actions`` obligation that has no ``engine_once`` row (an old child aborted before its
   intent), so no owned obligation is orphaned.
2. **Meta** (``Meta.step``, unit 2's spec [ap:VXED27] §6): the engine's one look at the three change feeds (the
   Claude Catalog's cards, OpenCode's session list, the NEXUS write journal) from their cursors; what it sees goes
   into its index and the journal (seat.started · seat.ended · steer.arrived · leg.changed · conductor.seated ·
   conductor.gone), within its 1 s budget.

2b. **The Switchboard** (``Switchboard.step``, spec VXED27 §15): the journal's events since its cursor matched against
   the watches and the rules (conductor_gone; a commitment's checks, acted once or recorded as would-have), the Manager
   on duty's watches (§15 of D0), the hang check, the mirror nodes. Its starts left by a crash are settled in step 1 by
   their socket's sessions; the Door carries no digest hook any more, so the Switchboard's notes are pending Mail rows.
3. **Seats** (``Seats.step``): recovery of a standing seat proved dead (once a minute, after the first readiness at
   boot: OpenCode, the Claude host and a Workflowy tab answer), every declared duty on the role's holder now (wake,
   nudge, the inbox's batch), the watch's coverage notice. The recovery look runs outside the pass ([ap:RKOXZ0]):
   one detached ``oc.sh standing ensure`` child on this store (the same ``recover.step_result``, its records, its
   tenure compare-and-swap and its 30-minute window), never a second while one is alive (its process witness,
   kept beside the store so a restarted keeper reads it too); the pass says the child's pid when it starts it and its
   exit and lines when it has ended. A store in memory, or a recovery world handed to this keeper (tests), keeps the
   look in the pass: a child can be given neither.
3b. **Mail** (``Mail.step``, W2-A [ap:Z6W2VV], W2-B §4.1): bounded index-only mailbox pass with zero native I/O —
    ensures the mailbox schema on first use, classifies dead worker custody, refreshes due ``waiting_for`` states,
    surfaces manager/Dan ``when='now'`` rows pending past 900 s once, advances the finite ``(cursor, H]`` handover wrap
    scan (including proved-unadmitted notice-only rearm), and launches detached ``oc-mail-<runtime>`` units only. Its
    Desk mirror and Seats return mirror are wired through runtime ``getattr`` (A1), so either companion may land first;
    the mailbox is injected into Seats and the Switchboard, and the legacy ``Door.settle`` reconciliation of message
    intents is retired entirely.
3c. **Docket** (``Docket.step``, W3-A §6.7): one bounded pass with zero Workflowy source reads — settles paid, moot
    and sealed resume debts, sends each keyed 30-minute reminder and 60-minute Manager review once, and emits one
    handover snapshot per new conductor tenure. The mailbox consumes the same ``instruction_valid`` fence, so a
    detached worker acts only on the effective revision of an open decision.
4. **Housekeeping** (hourly): what is closed and older than seven days leaves the store (the journal keeps 30 days) and settled mail messages (30-day body clear / 90-day tombstone prune via ``mail:retention``).
5. **Heartbeat** (``engine_heartbeat``): written as the pass starts and as it ends, with its steps and errors. Health
   reads it: a pass older than five minutes makes every role read ``unknown``. Every error of a pass (a step that
   raised, Workflowy unreachable) is said on its end beat and again on the next pass's first beat, until that pass ends
   and says its own, so a reader never sees it cleared mid-pass: a pass lasts a fraction of a second but starts on the
   same five-second marks, so a reader that also looks at fixed times (``oc.sh engine check``, once a minute) can land
   inside one at every look. In a Workflowy outage each pass begins as soon as the last ends, so an end beat lasts
   milliseconds and the first beats carry the ``workflowy`` error through. The check tells the primary after fifteen
   minutes of that, and of any other step's error once it is still there at its next look.

It tolerates OpenCode, the host or Workflowy being down: a step that cannot read says so in its errors and the next
pass runs it again; nothing is decided from an unreadable source. **Workflowy has a deadline:** every call a pass makes
into the Workflowy daemon gets at most ``WORKFLOWY_DEADLINE`` seconds (``workflowy_invocation.PassDeadline``), and all
its Workflowy waiting together gets ``WORKFLOWY_TOTAL`` seconds. The first call with no answer, or a spent total
(a daemon that answers slowly but inside each call's bound), makes every later call of that pass fail at once through
the same path. The pass goes on without Workflowy, so every duty that does not need it still
runs (the allocator's wake, the inbox's nudge and its batch to the last adopted primary, the coverage notice, the
watches' rings from Meta's index); what does need it waits whole for the next pass (Meta's journal lines, a
Switchboard event a rule must read for, a relay, the mirror, a recovery), and the pass's errors say ``workflowy:
unreachable``, on its end beat and on the first beat of the passes after it, until one ends without a miss.
**So has the Claude host** (Desk-316): every Claude host call a pass makes (``oc_backend.HostConnection``: the Door's
sends and receipts, the batch's relay through oc_steer and its reply read, Meta's Catalog, a check, a ring's look) gets
the same per-call seconds and total, on the same PassDeadline's own host leg. A host call with no answer, or the spent
total, makes every later host call of that pass refused at once, never a Workflowy call (nor the reverse); what needs
the host waits for the next pass, nothing is resent, and the pass's errors say ``claude host: unreachable`` the same
way. A stalled host costs a pass one bound, never the keeper.
"""
from __future__ import annotations

from dataclasses import dataclass
import inspect
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import time

from workflowy_invocation import PassDeadline, current_pass_deadline, pass_deadline

import oc_binding

from .dk import Docket
from .meta import Meta, index
from .meta.holds import decider as _decider
from .msg import Mail
from .msg.handover import handover_snapshot
from .msg.store import adapt_desk_valid
from .prog import Boom
from .room import Room
from .seats import KEEP_DAYS, Seats, health, policy, tenures
from .seats import mirror as _seats_mirror
from .store import (FILE_NAME, RETENTION_DELETE_LIMIT, RETENTION_EXAMINE_LIMIT, STORE_DIR_ENV, StaleBuildError,
                    RetentionStep, Store, step_retention_delete)
from .switchboard import Switchboard, commitments, return_actions, watches, owned_watch_counts

PASS_SECONDS = 5.0        # P3: one pass every five seconds
# One Workflowy daemon call of a pass, its reconnects and retries included, gets this long: a healthy call takes about a
# second, and the daemon retries a Workflowy 502 ten times from 2 s doubling (about 17 minutes) before it answers. It is
# under the 30 s the keeper's own page reads allow themselves (adopt_primary, the status page), so the pass's bound is
# the one that fires and trips the rest of the pass.
WORKFLOWY_DEADLINE = 25.0
# Total Workflowy waiting per pass, inside the same PassDeadline, not a timer on unrelated work. The journal's
# consecutive healthy pass-end gaps on 2026-12-03 15:26–16:00 UTC were at most 16.849 s (31 pairs), an upper bound
# on a pass's Workflowy waiting. The choice and broader journal evidence are recorded at [ap:ORH7AS], on [ap:XIMNDR].
WORKFLOWY_TOTAL = 60.0
WORKFLOWY = health.WORKFLOWY   # the pass's error key while Workflowy cannot be reached
CLAUDE_HOST = "claude host"    # ... and while the Claude host cannot be (the same PassDeadline's host leg)
JOURNAL_DAYS = 30         # the journal's rows (engine_events) are kept this long; `inbox_agent log` reads them
SETTLE_AFTER = 60.0       # an intent younger than this may still be another process's send in flight
RECOVERY_EVERY = 60.0     # recovery's liveness look, per pass at most this often
READY_EVERY = 30.0        # before the first readiness, it is asked at most this often
HOUSEKEEPING_EVERY = 3600.0
READ = object()           # Keeper(boot_at=READ): this machine's boot time (None: no reboot re-wake, for tests)
LAUNCHER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "oc.sh")   # the recovery look's child
RECOVERY_LOOK = "recovery-look"   # its process witness (.json) and its output (.log), beside the store
BOOKKEEPING_RECLAIM = "bookkeeping-reclaim"   # the detached journal-reclaim child's witness and log, beside the store


def boot_time() -> float | None:
    from oc_standing import boot_time as read
    found = read()
    return float(found) if found is not None else None


def _gone(session: str) -> bool:
    """Proof that nothing can arrive in ``session`` any more: its backend no longer has it (not merely ended)."""
    from oc_standing import read_session
    seen = read_session(session, resumable=False)
    return seen.alive is False and not seen.can_resume


def _ready() -> str | None:
    from oc_standing import readiness
    return readiness()


def _dispatch_sb_settle(settle_fn, key: str, *, intent_kind: str | None, target_key: str | None) -> str:
    """Settle one Switchboard obligation through the seam the Switchboard declares: the typed columns when its
    ``settle`` accepts them, the bare key for the current ``Switchboard.settle(self, key)`` signature. Introspection
    keeps the keeper free of any Switchboard package edit (P6 owns those)."""
    parameters = inspect.signature(settle_fn).parameters.values()
    accepts_typed = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in parameters) or (
        {"intent_kind", "target_key"} <= {p.name for p in parameters})
    if accepts_typed:
        return settle_fn(key, intent_kind=intent_kind, target_key=target_key)
    return settle_fn(key)


class _LiveWorkflowy:
    """The mirror step's production Workflowy port: one daemon call at a time, opened per call.

    The keeper's pass is synchronous, so this is the same bridge as ``engine/switchboard/mirror.py:WorkflowyDoor._call``:
    a private loop runs the daemon's async client under a bound, and the pass's ``PassDeadline`` still bounds the step.
    Tests never reach it: a ``world`` handed to the keeper names its own doubles."""

    def _call(self, operation):
        import asyncio

        async def go():
            from oc_common import WorkflowyHTTP
            async with WorkflowyHTTP() as wf:
                return await operation(wf)
        return asyncio.run(asyncio.wait_for(go(), 90))

    def read_note(self, handle: str):
        return self._call(lambda wf: wf.read_note(handle))

    def call(self, family: str, verb: str, params: dict | None = None):
        return self._call(lambda wf: wf.call(family, verb, params))


def _claims_open(row: dict) -> bool:
    """A raw mirror row's own claim; a row with no state is the open one (the root's historical shape)."""
    state = row.get("state")
    return state is None or str(state).strip().lower() in ("running", "open")


def _program_scope(value) -> str:
    """An observation's key (``[ap:P]``) as the canonical program scope; an existing scope is kept."""
    text = str(value or "").strip()
    if text.lower().startswith("program:"):
        return text
    return f"program:{text}"


@dataclass
class _RetentionSlot:
    """One table's stepped retention scan (P3 E3.2): resumes after its last examined ``(age, rowid)`` key until
    exhausted (never reset by the hourly clock), restarts immediately after a cycle that deleted rows, and waits
    ``HOUSEKEEPING_EVERY`` after a cycle that deleted nothing."""
    name: str
    step_fn: object
    label: str
    cursor: tuple[float, int] | None = None
    cycle_deleted: int = 0
    next_at: float = 0.0
    active: bool = False

    def ready(self, now: float) -> bool:
        return self.active or now >= self.next_at

    def run(self, now: float) -> dict:
        self.active = True
        res = self.step_fn(now, self.cursor)
        self.cycle_deleted += res.deleted
        if not res.exhausted:
            self.cursor = res.cursor
        else:
            self.cursor = None
            if self.cycle_deleted > 0:
                self.cycle_deleted = 0
                self.active = True
            else:
                self.cycle_deleted = 0
                self.active = False
                self.next_at = now + HOUSEKEEPING_EVERY
        did = [f"{res.deleted} {self.label} pruned"] if res.deleted else []
        return {"did": did, "errors": []}


@dataclass
class _PieceSlot:
    """One hourly piece (or stepped hourly piece) scheduled in a pass of its own."""
    name: str
    run_fn: object
    next_at: float = 0.0
    active: bool = False

    def ready(self, now: float) -> bool:
        return self.active or now >= self.next_at

    def run(self, now: float) -> dict:
        self.active = True
        try:
            got = self.run_fn(now)
        except Exception as error:  # noqa: BLE001 — one piece's failure never blocks another
            self.active = False
            self.next_at = now + HOUSEKEEPING_EVERY
            return {"did": [], "errors": [f"{self.name}: {type(error).__name__}: {' '.join(str(error).split())[:200]}"]}
        if isinstance(got, dict):
            done = bool(got.get("done", True))
            did = [s for s in (got.get("did") or []) if s]
            errors = list(got.get("errors") or [])
        else:
            done = True
            did = [got] if got else []
            errors = []
        if done:
            self.active = False
            self.next_at = now + HOUSEKEEPING_EVERY
        return {"did": did, "errors": errors}


# @beacon[
#   id=engine@Keeper,
#   slice_labels=opc-engine,opc-host-callers,opc-desk-delivery,opc-mail,
#   kind=ast,
#   comment=Runs serial typed keeper passes in production Before (origin/main 2e344e4ea): bounded recovery, Meta feeds, closes, standing duties (incl. inbox batch and detached Desk offers), Mail, allocator, Docket, Boom, and round-robin housekeeping, injecting Desk, return, and ingress Mail mirrors and exiting 75 on StaleBuildError. Inactive on staging d2/part2 where engine.meta and legacy engine.seats modules (all except forks) are deleted.,
# ]
class Keeper:
    """One keeper over one store. ``world`` (tests) passes each step its doubles: ``ready() → None | why``,
    ``gone(session) → bool`` and ``seats`` (Seats.step's world: recover, batch, wake, nudge). ``deadline``: the
    seconds one Workflowy daemon call may take (``WORKFLOWY_DEADLINE``); ``workflowy_total``: the pass's total Workflowy
    waiting (``WORKFLOWY_TOTAL``), inside that same PassDeadline."""

    def __init__(self, store: Store, seats: Seats | None = None, *, boot_at=READ, world: dict | None = None,
                 clock=time.time, deadline: float = WORKFLOWY_DEADLINE, workflowy_total: float = WORKFLOWY_TOTAL):
        self.deadline = float(deadline)
        self.workflowy_total = float(workflowy_total)
        self.store = store
        if isinstance(store, Store) and not getattr(store, "read_only", False):
            # Writer-only initialization: the 17 alloc_* tables exist before the keeper's first pass reads them;
            # on an existing W1-F2 database imported_w6_at stays NULL until the one-time import commits.
            from .alloc import Allocator
            Allocator(store).ensure_schema()
        self.seats = seats if seats is not None else Seats(store)
        self.world = dict(world or {})
        # Meta reads the Switchboard's watches only through these two, so it never names an sb_* table (§9).
        self.meta = Meta(store, self.seats, **{"watched": lambda: _watched(store), "open_work": lambda program:
                                                 _open_work(store, program), **(self.world.get("meta") or {})})
        self.switchboard = Switchboard(store, self.seats, self.meta)
        self.closes = self.meta.closes
        self.closes.door = self.world.get("close_door", self.seats.door)
        self.closes.read_holds = Room.over(store, meta=self.meta, seats=self.seats, clock=clock).holds
        from proc_witness import boot_id
        self.closes.boot_id = boot_id()   # startup I/O only; Close.step never reads /proc
        self.clock = clock
        # W4-C Boom authority: constructed before the housekeeping slots, whose lambdas call it. Only constructing it
        # here; Boom.step and the prog:boom_runs / prog:boom_blobs slots run on the pass and stay SQLite-only.
        self.boom = Boom(store, clock=clock)
        # The durable mailbox consumer (W2-A §6.7, W2-B §4.1): `meta` and `door` are this keeper's own readers. The
        # Desk mirror and the Seats return mirror are wired through runtime getattr (A1), so neither companion must
        # exist first; the mailbox is injected into the seats and the Switchboard for their migrated senders. Its
        # tables are admitted at the first pass (`_mail_step`), never here: constructing a keeper only reads, and
        # `oc.sh engine status` builds one over whatever store it was handed.
        from . import desk as engine_desk
        from .seats import batch as seats_batch
        from .seats import queue as seats_queue
        self.mail = Mail(store, self.seats, meta=self.meta, door=self.seats.door, clock=self.clock,
                         desk_valid=adapt_desk_valid(store, getattr(engine_desk, "delivery_valid", None)),
                         desk_mirror=getattr(engine_desk, "mirror_mail", None),
                         return_mirror=getattr(seats_batch, "on_mail_returned", None),
                         seats_mirror=seats_queue.on_mail_settled)
        self.seats.mail = self.mail
        self.switchboard.mail = self.mail
        self.switchboard.watches.mail = self.mail
        self._mail_ready = False
        # The docket's keeper pass (W3-A §6.7): one Docket over this keeper's own readers. `desk` is read from an
        # optional attribute a caller may set and is never assigned here: the keeper composes no Desk of its own.
        # The mailbox consumes the same fence, so a detached worker acts only on an effective revision.
        self.docket = Docket(store, mail=None, desk=getattr(self, "desk", None),
                             meta=self.meta, seats=self.seats, clock=self.clock)
        self.docket.mail = self.mail
        self.mail.instruction_valid = self.docket.instruction_valid
        self._docket_ready = False
        self.boot_at = _quiet(boot_time) if boot_at is READ else boot_at
        beat = self.heartbeat()
        self.number = int(beat["pass"]) if beat else 0
        # The last pass's errors, said again on the next pass's first beat (run_pass); a restart keeps them. Never its
        # delivery table's: every pass reads its own before its first beat.
        self.carried = {name: said for name, said in (beat["errors"] if beat else {}).items() if name != health.TABLE}
        self.ready, self.waiting = False, None
        self.next_ready = self.next_recovery = 0.0
        # The one detached reclaim child this keeper started (WO-11's single flight): None, or the Popen whose exit
        # frees the next launch.
        self._alloc_reclaim_proc = None
        self._hk_slots = self._build_housekeeping_slots()
        self._hk_cursor = 0
        self.pass_started_at, self.step_now = None, None   # what a capture of this keeper reads (capture_context)
        self.recovery = self._look_witness()   # a recovery look an earlier keeper left running is read, never doubled
        self.bookkeeping_reclaim = self._bookkeeping_reclaim_witness()   # its child is read, never doubled

    # ------------------------------------------------------------------ the interface

    def run_pass(self, now: float | None = None) -> dict:
        """One pass (§5's order) → {pass, started_at, ended_at, steps: {name: [what it did]}, errors: {name: [...]}}.
        Its Workflowy daemon calls share one PassDeadline: when one gets no answer or their total Workflowy waiting is
        spent, the rest of the pass runs without Workflowy and ``errors["workflowy"]`` names the cause, on its end beat
        and on the next pass's first beat, which a pass
        in an outage writes at once (no pause after a pass that waited out the deadline); a pass that ends without a
        miss clears it. So the heartbeat says it for as long as no pass reaches Workflowy. Every other error of a pass
        (a step that raised) is said on its end beat and on the next pass's first beat too, so a reader that looks
        mid-pass never sees it cleared; what that pass finds replaces it at its end. Its Claude host calls are bounded
        on that deadline's host leg (their own per-call figure, the same total), said the same way under
        ``errors["claude host"]``; a readiness watch the leg cut (a slow resume, never an outage) is a step line under
        ``steps["claude host"]``."""
        now = self.clock() if now is None else now
        start = time.monotonic()
        self.number += 1
        self.pass_started_at = now
        report: dict = {"pass": self.number, "started_at": now, "steps": {}, "errors": {}}
        self._step(report, health.TABLE, self._table)   # before the first beat: both beats of every pass say it
        self._beat(now, None, {**report, "errors": {**self.carried, **report["errors"]}})   # the last pass's said again
        reach = PassDeadline(self.deadline, total=self.workflowy_total)
        with pass_deadline(reach):
            self._step(report, "intents", lambda: self._settle(now))
            self._step(report, "meta", lambda: self.meta.step(now))        # the one look, first (spec VXED27 §6)
            # W4-A P8 (§6.2): the one place the human mirror is adopted/revised, immediately after Meta's look.
            self._step(report, "mirror", lambda: self._mirror_step(now))
            self._step(report, "holds", lambda: self.meta.admit_holds(now))   # P3 E1.5: inert until the host lists hold
            self._step(report, "closes", lambda: self._close_pass(now))
            self._step(report, "switchboard", lambda: self.switchboard.step(now, world=self.world.get("switchboard")))
            self._step(report, "boom", lambda: self.boom.step(now))   # W4-C: zero-I/O owner/publication recovery
            recover = self._is_ready(now) and now >= self.next_recovery
            if recover:
                self.next_recovery = now + RECOVERY_EVERY
            detached = self._detached_recovery()   # the look in its own child: the pass never waits on its start
            if detached and (recover or self.recovery is not None):
                self._step(report, "recovery", lambda: self._recovery_look(now, due=recover))
            seats_world = {"holder_live": self.meta.holder_live, **(self.world.get("seats") or {})}
            self._step(report, "seats", lambda: self.seats.step(now, boot_at=self.boot_at,
                                                                recover_=recover and not detached,
                                                                world=seats_world))
            self._step(report, "mail", lambda: self._mail_step(now))
            self._step(report, "alloc", lambda: self._alloc_step(now))
            self._step(report, "docket", lambda: self._docket_step(now))
            if not self.ready and self.waiting:
                report["steps"].setdefault("recovery", []).append(f"recovery waits: {self.waiting}")
            if self._housekeeping_due(now):
                self._step(report, "housekeeping", lambda: self._housekeeping(now))
        self.carried = {name: said for name, said in report["errors"].items() if name != health.TABLE}
        for key, first, misses in ((WORKFLOWY, reach.first, reach.misses),
                                   (CLAUDE_HOST, reach.host_first, reach.host_misses)):
            if not first:
                continue
            later = misses - 1
            report["errors"][key] = [f"unreachable: {first}"
                                     + (f"; {later} later call(s) this pass not made" if later else "")
                                     + "; what needs it waits for the next pass"]
            self.carried[key] = [f"unreachable at pass {self.number}, the last to end: {first}; this pass tries again"]
        if reach.host_cuts:   # a resumed session not ready inside its watch: a slow resume, said as a step, no outage
            report["steps"].setdefault(CLAUDE_HOST, []).append(
                f"{reach.host_cuts} readiness watch(es) cut at the pass's bound: nothing sent, tried again later")
        report["ended_at"] = now + (time.monotonic() - start)
        self._beat(now, report["ended_at"], report)
        return report

    def _close_pass(self, now):
        result = self.closes.step(now=now, read_watches=lambda: owned_watch_counts(store=self.store))
        return {"did": [f"{name.replace('_', ' ')} {count}" for name, count in result.items()
                        if name != "errors" and count], "errors": result["errors"]}

    def _mirror_step(self, now: float) -> dict:
        """Adopt/repair the one-way human mirror after Meta's look, then admit retired handovers' teardown."""
        observations = dict(getattr(self.meta, "last_mirror_observations", None) or {})
        obs_reads = int(getattr(self.meta, "last_mirror_reads", 0) or 0)
        wf, _ = self._mirror_port()
        result = _seats_mirror.reconcile_mirror(
            self.store, self.seats.roles, self.meta, wf, observations=observations,
            mail_send=self.mail.send, notice_builder=handover_snapshot, now=now)
        did = [f"checked {len(observations)} root(s) "
               f"({obs_reads} observe, {result.reads} read(s), {result.edits} edit(s))"]
        if result.adopted:
            did.append(f"adopted {result.adopted} unmirrored tenure(s) from a Workflowy root")
        if result.repaired:
            did.append(f"repaired {result.repaired} root mirror(s)")
        did.extend(result.conflicts)
        errors = list(result.errors)
        did.extend(self._mirror_lost_open(observations))
        did.extend(self._mirror_handover_backstop(now, errors))
        return {"did": did, "errors": errors}

    def _mirror_port(self):
        """The pass's Workflowy port: the world's double, else the live WorkflowyHTTP client outside a test world."""
        wf = self.world.get("wf") or self.world.get("workflowy")
        if wf is not None:
            return wf, None
        if self.world:          # a world handed to this keeper names its own doubles: never live I/O in tests
            return None, None
        from oc_common import WorkflowyHTTP
        return WorkflowyHTTP, None

    def _mirror_lost_open(self, observations: dict) -> list[str]:
        """Say when a root lost its open tenure's row while a retired row still claims to run it (P8.5/F4)."""
        said = []
        for handle, rows in (observations or {}).items():
            observed = [row for row in (rows or ()) if isinstance(row, dict)]
            if not observed:
                continue
            holder = tenures.holder(self.store, self.seats.roles, "conductor", scope=_program_scope(handle))
            if holder is None:
                continue
            if any(str(row.get("number")) == str(holder.number)
                   and oc_binding.row_session_id(row) == holder.session for row in observed):
                continue
            stale = next((row for row in observed
                          if _claims_open(row) and str(row.get("number")) != str(holder.number)), None)
            if stale is None:
                continue
            said.append(f"mirror_conflict: {handle} root mirror omits open tenure -{holder.number:03d} "
                        f"({holder.session}) while -{int(stale.get('number') or 0):03d} claims open; "
                        "repaired one-way")
        return said

    def _mirror_handover_backstop(self, now: float, errors: list) -> list[str]:
        """Admit the teardown a committed handover's immediate close may never have reached (level-triggered)."""
        try:
            self.closes.ensure(self.store)
            rows = self.store.read(
                "SELECT scope, number, session FROM seats_tenures "
                "WHERE scope LIKE 'program:%' AND state='ended' AND ending='handed_over'")
        except Exception as error:  # noqa: BLE001 — an unreadable store is said, never fatal to the pass
            errors.append(f"handover backstop: {type(error).__name__}: {' '.join(str(error).split())[:160]}")
            return []
        said = []
        for row in rows:
            sid = row["session"]
            try:
                if index.session(self.store, sid) is None:
                    continue    # not indexed: no card generation, and nothing proved about its teardown
                closed, _more, _cursor = self.closes.list(self.store, session_id=sid, limit=1)
                if closed:
                    continue    # a close of any mode already covers this session
                view = self.meta.session(sid, index_only=True)
                generation = view.generation
                if generation is None:
                    generation = ((view.assessment or {}).get("identity") or {}).get("generation")
                if generation is None and sid.startswith("ses_"):
                    generation = 0
                if not isinstance(generation, int) or isinstance(generation, bool) or generation < 0:
                    said.append(f"handover backstop: {sid} has no resolvable generation; left for a later pass")
                    continue
                self.closes.admit(sid, generation=generation, mode="handover",
                                  decider=_decider("dan", f"retired Conductor -{int(row['number']):03d}"),
                                  now=now, dispatch=False)
                said.append(f"handover close admitted for {sid} (retired Conductor -{int(row['number']):03d})")
            except Exception as error:  # noqa: BLE001 — one unreachable session never stops the step
                errors.append(f"handover backstop {sid}: {type(error).__name__}: "
                              f"{' '.join(str(error).split())[:160]}")
        return said

    # @beacon[
    #   id=engine@Keeper.run,
    #   slice_labels=opc-engine,opc-engine-check,
    #   kind=ast,
    #   comment=The loop oc-engine.service runs: run_pass, a line only when a step did something or raised, the rest of five seconds (PASS_SECONDS), again; a StaleBuildError closes the store and exits 75, the one status RestartPreventExitStatus keeps systemd from restarting.,
    # ]
    def run(self, *, passes: int | None = None, sleep=time.sleep, out=None) -> None:
        """Pass after pass, every five seconds (``passes``: stop after that many, for tests and ``--passes``).

        A ``StaleBuildError`` (a breaking floor raised by a newer build while this one runs) is never a step failure to
        retry: the store is closed (releasing WAL), one line says why, and the process exits 75, which
        ``RestartPreventExitStatus=75`` keeps systemd from auto-restarting ahead of the cutover order."""
        try:
            done = 0
            while passes is None or done < passes:
                began = time.monotonic()
                report = self.run_pass()
                done += 1
                if out is not None and (any(report["steps"].values()) or report["errors"]):
                    out(line(report))
                sleep(max(0.0, PASS_SECONDS - (time.monotonic() - began)))
        except StaleBuildError as error:
            try:
                self.store.close()
            except Exception:  # noqa: BLE001 — closing is a courtesy before exit; exit 75 is the contract
                pass
            print(f"oc-engine keeper stops: {error}", file=sys.stderr, flush=True)
            raise SystemExit(75) from None

    def capture_context(self) -> dict:
        """What a capture of this keeper reads of it (``engine.capture``'s Python view, run by a signal on the main
        thread, perhaps mid-pass): the pass, when it began, the step it is in (None between steps), and that pass's
        Workflowy deadline as it stands (None between passes): its bounds, the waiting spent, the calls waiting now and
        its first miss. Plain attributes only, never a method that takes the deadline's lock: the pass a capture
        interrupts may hold it. ``claude_host``: the same deadline's Claude host leg (its own per-call figure), read the
        same way, with ``cuts``: readiness watches that ran out this pass (a slow resume, not an outage)."""
        deadline = current_pass_deadline()
        reach = host = None
        if deadline is not None:
            since, waiting = deadline._since, deadline._waiting
            spent = deadline._spent + (deadline.clock() - since if waiting and since is not None else 0.0)
            reach = {"per_call": deadline.seconds, "total": deadline.total, "spent": round(spent, 3),
                     "waiting_calls": waiting, "first_miss": deadline.first, "misses": deadline.misses}
            since, waiting = deadline._host_since, deadline._host_waiting
            spent = deadline._host_spent + (time.monotonic() - since if waiting and since is not None else 0.0)
            host = {"per_call": deadline.host_seconds, "total": deadline.total, "spent": round(spent, 3),
                    "waiting_calls": waiting, "first_miss": deadline.host_first, "misses": deadline.host_misses,
                    "cuts": deadline.host_cuts}
        return {"pass": self.number, "pass_started_at": self.pass_started_at, "step": self.step_now,
                "workflowy": reach, "claude_host": host}

    def heartbeat(self) -> dict | None:
        rows = self.store.read("SELECT * FROM engine_heartbeat WHERE id=1")
        if not rows:
            return None
        beat = dict(rows[0])
        for k in ("steps", "errors"):
            beat[k] = json.loads(beat[k]) if beat.get(k) else {}
        return beat

    # ------------------------------------------------------------------ the steps

    @staticmethod
    def _table() -> None:
        """The delivery table this process loaded (``policy.load``: read at the first pass, never again): one it could
        not read raises its TableError here on every pass, so the heartbeat carries it until a restart reads a good
        one."""
        policy.load()

    # @beacon[
    #   id=engine@Keeper._settle,
    #   slice_labels=opc-engine,opc-data-questions,
    #   kind=ast,
    #   comment=Reconcile overdue engine_once rows whose outcome IS NULL on each keeper pass by their typed owner_module: rows owned by 'sb' are delegated to Switchboard.settle with their intent_kind and target_key, every other row is reported as an unexpected non-sb pending intent (Door.settle retired) and never resent, and one bounded indexed check recovers sb_actions obligations (state 'intended', would 0, older than SETTLE_AFTER) that lack an engine_once row; rows already settled as 'pending' are not re-selected.,
    # ]
    def _settle(self, now: float) -> list[str]:
        said = []
        seen_keys: set[str] = set()
        for pending in self.store.intents_pending():
            if now - pending.intent_at < SETTLE_AFTER:
                continue
            if pending.owner_module == "sb":
                seen_keys.add(pending.key)
                said.append(_dispatch_sb_settle(
                    self.switchboard.settle, pending.key,
                    intent_kind=pending.intent_kind, target_key=pending.target_key or pending.key))
            else:
                said.append(f"{pending.key}: unexpected non-sb pending intent (Door.settle retired)")
        if self.store.read("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sb_actions'"):
            orphans = self.store.read(
                "SELECT key, kind FROM sb_actions "
                "WHERE state = 'intended' AND would = 0 AND intended_at IS NOT NULL AND intended_at <= ? "
                "AND key IS NOT NULL "
                "AND NOT EXISTS (SELECT 1 FROM engine_once WHERE engine_once.key = sb_actions.key) "
                "ORDER BY intended_at, id LIMIT 64",
                (now - SETTLE_AFTER,),
            )
            for row in orphans:
                key = row["key"]
                if key in seen_keys:
                    continue
                seen_keys.add(key)
                said.append(_dispatch_sb_settle(
                    self.switchboard.settle, key, intent_kind=row["kind"], target_key=key))
        return said

    def _mail_step(self, now: float) -> dict:
        """One bounded mailbox pass in the keeper loop: index-only reads, zero native I/O, launches only.

        ``Keeper._step`` reads ``did``/``errors`` from a mapping, while ``Mail.step`` answers its own four counters,
        so they are turned into step lines here (and the step is absent from ``report["steps"]`` when nothing moved).
        """
        if not self._mail_ready:
            Mail.ensure(self.store)   # the mailbox's tables, once, at the first pass that steps it
            self._mail_ready = True
        summary = self.mail.step(now, world=self.world.get("mail"))
        if not isinstance(summary, dict):
            return {"did": [str(summary)] if summary else [], "errors": []}
        if "did" in summary or "errors" in summary:
            return summary
        did: list[str] = []
        if summary.get("dead_classified"):
            did.append(f"{summary['dead_classified']} dead attempt(s) classified")
        if summary.get("overdue_notices"):
            did.append(f"{summary['overdue_notices']} overdue notice(s)")
        if summary.get("handover_scanned"):
            did.append(f"{summary['handover_scanned']} handover review(s) scanned")
        launched = summary.get("launched") or []
        if launched:
            did.append("launched " + ", ".join(str(r) for r in launched))
        return {"did": did, "errors": []}

    def _docket_step(self, now: float) -> dict:
        """One bounded docket pass in the keeper loop (W3-A §6.7): resume debts and handover snapshots, no card reads.

        ``Keeper._step`` reads ``did``/``errors`` from a mapping, while ``Docket.step`` answers six counters, so they
        are turned into step lines here. The step is said even when every counter is zero (``checked 0``), so
        ``report["steps"]["docket"]`` always proves the pass ran it.
        """
        if not self._docket_ready:
            Docket.ensure(self.store)   # the docket's tables, once, at the first pass that steps it
            self._docket_ready = True
        summary = self.docket.step(now, world=self.world.get("docket"))
        if not isinstance(summary, dict):
            return {"did": [str(summary)] if summary else ["checked 0"], "errors": []}
        did: list[str] = []
        if summary.get("debts_checked"):
            did.append(f"{summary['debts_checked']} resume debt(s) checked")
        if summary.get("closed"):
            did.append(f"{summary['closed']} resume debt(s) closed")
        if summary.get("reminded"):
            did.append(f"{summary['reminded']} resume reminder(s)")
        if summary.get("escalated"):
            did.append(f"{summary['escalated']} resume review(s) escalated")
        if summary.get("watermarks_seeded"):
            did.append(f"{summary['watermarks_seeded']} handover watermark(s) seeded")
        if summary.get("handovers_sent"):
            did.append(f"{summary['handovers_sent']} handover snapshot(s) sent")
        return {"did": did or ["checked 0"], "errors": []}


    # @beacon[
    #   id=engine@Keeper._alloc_step,
    #   slice_labels=opc-engine,opc-allocator,
    #   kind=ast,
    #   comment=One allocator reconcile inside a keeper pass: read only local indexed SQLite (sealed programs from meta_programs, card resumes from meta_programs.records' own resumed_at — top level or under its card — decoded in Python, and mailbox states for pending steer messages), hand them to Allocator.reconcile_step, and return no line when all four counts are zero so a quiet pass keeps its exact step list. Zero Workflowy HTTP, zero disk I/O, zero json_extract over alloc_*.,
    # ]
    def _alloc_step(self, now: float) -> list:
        """Advance the allocator's quiet-system states from local SQLite only; [] when nothing moved."""
        from .alloc import Allocator
        sealed = set()
        if self.store.read("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta_programs'"):
            try:
                for row in self.store.read("SELECT core FROM meta_programs WHERE status='sealed'"):
                    core = str(row["core"] or "").strip()
                    if core:
                        sealed.add(core if core.upper().startswith("[AP:") else f"[ap:{core.upper()}]")
            except Exception:  # noqa: BLE001 — an unreadable index means no program is called sealed here
                sealed = set()
        resumes = {}
        if self.store.read("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta_programs'"):
            try:
                columns = {row["name"] for row in self.store.read("PRAGMA table_info(meta_programs)")}
                if "records" in columns:
                    # The program root's own records are the resume authority; they are decoded here, in Python,
                    # because the allocator row's JSON columns are the only ones this store selects through SQL.
                    for row in self.store.read("SELECT handle, core, records FROM meta_programs "
                                               "WHERE records IS NOT NULL"):
                        records = row["records"]
                        records = json.loads(records) if isinstance(records, str) else records
                        if not isinstance(records, dict):
                            continue
                        resumed = records.get("resumed_at")
                        if resumed is None and isinstance(records.get("card"), dict):
                            resumed = records["card"].get("resumed_at")
                        if isinstance(resumed, bool) or not isinstance(resumed, (int, float)) \
                                or not math.isfinite(resumed):
                            continue
                        text = str(row["handle"] or row["core"] or "").strip()
                        if not text:
                            continue
                        core = text[4:-1] if text.upper().startswith("[AP:") and text.endswith("]") else text
                        prog = f"[ap:{core.upper()}]"
                        resumes[prog] = max(resumes.get(prog, float(resumed)), float(resumed))
            except Exception:  # noqa: BLE001 — no readable resume stamps: resume holds wait for the next pass
                resumes = {}
        mail_states = {}
        if self.store.read("SELECT 1 FROM sqlite_master WHERE type='table' AND name='msg_messages'") and \
                self.store.read("SELECT 1 FROM sqlite_master WHERE type='table' AND name='alloc_actuations'"):
            try:
                ids = [row["message_id"] for row in self.store.read(
                    "SELECT DISTINCT message_id FROM alloc_actuations WHERE message_id IS NOT NULL")]
                if ids:
                    marks = ",".join("?" for _ in ids)
                    for row in self.store.read(f"SELECT id, state FROM msg_messages WHERE id IN ({marks})",
                                               tuple(ids)):
                        mail_states[int(row["id"])] = row["state"]
            except Exception:  # noqa: BLE001 — mail states are re-read next pass
                mail_states = {}
        summary = Allocator(self.store).reconcile_step(now, sealed_programs=sealed, card_resumes=resumes,
                                                       mail_states=mail_states)
        if not any(summary.values()):
            return []
        return [f"{key.replace('_', ' ')} {count}" for key, count in summary.items() if count]

    def _is_ready(self, now: float) -> bool:
        """Before the first recovery: OpenCode, the Claude host and a Workflowy tab answer (asked every 30 s)."""
        if self.ready:
            return True
        if now < self.next_ready:
            return False
        self.next_ready = now + READY_EVERY
        try:
            why = (self.world.get("ready") or _ready)()
        except Exception as error:  # noqa: BLE001 — not answering is not ready
            why = f"{type(error).__name__}: {error}"
        self.ready, self.waiting = why is None, why
        return self.ready

    def _detached_recovery(self) -> bool:
        """Whether the recovery look runs in its own child: a store on disk under its own name (the child opens the
        same file through OC_ENGINE_DIR) and no recovery world handed to this keeper (a child cannot be given one)."""
        path = getattr(self.store, "path", None)   # a reader's stand-in store (engine status) has none: in the pass
        return (path is not None and Path(path).name == FILE_NAME
                and "recover" not in (self.world.get("seats") or {}))

    def _look_paths(self) -> tuple[Path, Path]:
        folder = Path(self.store.path).parent
        return folder / f"{RECOVERY_LOOK}.json", folder / f"{RECOVERY_LOOK}.log"

    def _look_witness(self) -> dict | None:
        """The recovery look's process witness, as the keeper that spawned it wrote it beside the store."""
        if not self._detached_recovery():
            return None
        try:
            return json.loads(self._look_paths()[0].read_text())
        except (OSError, ValueError):
            return None

    # @beacon[
    #   id=engine@recovery_look,
    #   slice_labels=opc-engine,
    #   kind=ast,
    #   comment=Keeper's minute recovery look outside its pass: spawns at most one detached `oc.sh standing ensure` child on this store (OC_ENGINE_DIR) tracked by private witness files recovery-look.json and recovery-look.log beside the store; reports pid/exit/lines once ended without waiting on a recovery start.,
    # ]
    def _recovery_look(self, now: float, *, due: bool) -> list[str]:
        """The recovery look in its own child (when ``due``), never a second while one is alive; an ended one is said
        once, with its exit and its last lines, and forgotten."""
        said = []
        look = self.recovery
        if look is not None:
            proc = look.get("proc")
            code = proc.poll() if proc is not None else None
            running = code is None if proc is not None else return_actions.claimant_alive(look) is not False
            if running:
                if due:
                    said.append(f"recovery look pid {look.get('pid')} still running (since "
                                f"{time.strftime('%H:%M:%S', time.gmtime(look.get('at') or 0))} UTC): no second look")
                return said
            try:
                lines = [x for x in Path(look["log"]).read_text(errors="replace").splitlines() if x.strip()][-3:]
            except (OSError, KeyError, TypeError):
                lines = []
            said.append(f"recovery look pid {look.get('pid')} ended: exit "
                        + (str(code) if code is not None else "unknown (it began before this keeper)")
                        + (": " + " · ".join(" ".join(x.split())[:200] for x in lines) if lines else ""))
            self.recovery = None
            self._look_paths()[0].unlink(missing_ok=True)
        if due:
            witness, log = self._look_paths()
            launcher = self.world.get("recovery_launcher") or LAUNCHER
            with log.open("wb", buffering=0) as out:
                proc = subprocess.Popen(["bash", launcher, "standing", "ensure"], stdout=out, stderr=out,
                                        stdin=subprocess.DEVNULL, start_new_session=True,
                                        env={**os.environ, STORE_DIR_ENV: str(witness.parent)})
            look = {**(return_actions._witness(proc.pid) or {"pid": proc.pid, "start": None}), "at": now,
                    "log": str(log)}
            part = witness.with_name(witness.name + ".tmp")
            part.write_text(json.dumps(look))
            os.replace(part, witness)
            self.recovery = {**look, "proc": proc}
            said.append(f"recovery look started: pid {proc.pid} (oc.sh standing ensure; its lines: {log})")
        return said

    def _build_housekeeping_slots(self) -> list:
        """All stepped retention rules and isolated hourly pieces, scheduled at most one per pass in round-robin."""
        slots: list = [
            _RetentionSlot("seats:recoveries", lambda now, after: self._prune_recoveries_step(now, after),
                           f"recovery row(s) older than {KEEP_DAYS:g} days"),
            _RetentionSlot("meta:sessions", lambda now, after: self._prune_sessions_step(now, after),
                           "old session row(s)"),
            _RetentionSlot("engine:once", lambda now, after: self._prune_once_step(now, after),
                           "settled once-only record(s) older than 7 days"),
            _RetentionSlot("engine:events", lambda now, after: self._prune_events_step(now, after),
                           f"journal event(s) older than {JOURNAL_DAYS} days"),
            _RetentionSlot("mail:retention", lambda now, after: self.mail.prune_step(now, after),
                           "settled mail message(s)"),
            _RetentionSlot("prog:boom_runs", lambda now, after: self.boom.prune_runs_step(now, after=after),
                           "old boom run row(s) older than 30 days"),
            _RetentionSlot("prog:bookkeeping_items",
                           lambda now, after: self._prune_bookkeeping_items_step(now, after),
                           "settled/retired conductor item(s) older than 90 days"),
            _RetentionSlot("prog:bookkeeping_journals",
                           lambda now, after: self._prune_bookkeeping_journals_step(now, after),
                           "pruned operation journal row(s) older than 90 days"),
            _RetentionSlot("alloc:retention", lambda now, after: self._alloc_prune(now, after), "allocator"),
        ]
        for role in self.seats.queue_roles():
            slots.append(_PieceSlot(f"seats:queue:{role}", lambda now, r=role: self.seats.prune_queue(r, now)))
        slots.extend([
            _PieceSlot("seats:policy", lambda now: self.seats.prune_policy(now)),
            _PieceSlot("seats:offers", lambda now: self.seats.prune_offers(now)),
            _PieceSlot("switchboard", lambda now: self.switchboard.housekeeping(now)),
            _PieceSlot("meta:history", lambda now: self.meta.housekeeping_history(now)),
            _PieceSlot("meta:kinds", lambda now: self.meta.housekeeping_kinds_step(now)),
            _PieceSlot("prog:boom_blobs", lambda now: self.boom.sweep_idle_blobs(now)),
        ])
        return slots

    def _housekeeping_due(self, now: float) -> bool:
        return any(slot.ready(now) for slot in self._hk_slots)

    def _alloc_prune(self, now: float, after=None):
        """One allocator retention step; eligible artifact files are reclaimed by ONE detached launcher, never here."""
        from .alloc import Allocator
        result = Allocator(self.store).prune_step(now, after=after, limit=50)
        # Single flight: while the child this keeper started is still running there is nothing to start again.
        proc = self._alloc_reclaim_proc
        if proc is not None:
            if proc.poll() is None:
                return result
            self._alloc_reclaim_proc = None
        try:
            from .alloc.store import _artifact_root
            root = _artifact_root().resolve()
            # Only rows whose file the reclaim verb can actually unlink are a trigger: a row outside the allocator
            # state directory would be left there for ever, so it never starts a child on every pass.
            rows = self.store.read("SELECT path FROM alloc_artifacts WHERE reclaim_eligible=1 LIMIT 64")
            eligible = any(root in Path(row["path"]).expanduser().resolve().parents for row in rows)
        except Exception:  # noqa: BLE001 — the prune itself already reported; eligibility is a courtesy trigger
            eligible = False
        if eligible:
            try:
                from published_source import stable_entry
                launcher = stable_entry("scripts/oc.sh", origin=__file__)
                self._alloc_reclaim_proc = subprocess.Popen(
                    ["/bin/bash", str(launcher), "room", "allocator", "reclaim-artifacts",
                     "--limit", "32", "--budget-s", "10"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                    start_new_session=True)
            except Exception:  # noqa: BLE001 — a launcher that will not start never fails the retention step
                pass
        return result

    def _prune_recoveries_step(self, now: float, after=None) -> RetentionStep:
        return self.seats.prune_recoveries_step(now, after=after)

    def _prune_sessions_step(self, now: float, after=None) -> RetentionStep:
        return self.meta.prune_sessions_step(now, after=after)

    def _prune_once_step(self, now: float, after=None, *,
                         delete_limit: int = RETENTION_DELETE_LIMIT,
                         examine_limit: int = RETENTION_EXAMINE_LIMIT) -> RetentionStep:
        """One bounded indexed step over ``engine_once`` (P3 E3.2): settled rows older than 7 days."""
        old = now - 7 * 86400
        with self.store.write("engine") as tx:
            return step_retention_delete(
                tx, table="engine_once", age_expr="outcome_at", cutoff=old, after=after,
                columns="outcome", predicate=lambda row: row["outcome"] is not None,
                nullable_age=True, delete_limit=delete_limit, examine_limit=examine_limit,
            )

    def _prune_events_step(self, now: float, after=None, *,
                           delete_limit: int = RETENTION_DELETE_LIMIT,
                           examine_limit: int = RETENTION_EXAMINE_LIMIT) -> RetentionStep:
        """One bounded indexed step over ``engine_events`` (P3 E3.2): rows older than ``JOURNAL_DAYS``."""
        old = now - JOURNAL_DAYS * 86400
        with self.store.write("engine") as tx:
            return step_retention_delete(
                tx, table="engine_events", age_expr="at", cutoff=old, after=after,
                delete_limit=delete_limit, examine_limit=examine_limit,
            )

    def _prune_bookkeeping_items_step(self, now: float, after=None) -> RetentionStep:
        """One SQLite-only step over ``prog_conductor_items``: settled/retired rows older than 90 days; open never."""
        from .prog.bookkeeping import Bookkeeping
        return Bookkeeping(self.store).prune_items_step(now, after=after)

    def _prune_bookkeeping_journals_step(self, now: float, after=None) -> RetentionStep:
        """One SQLite-only step over ``prog_operation_journals``, then at most one detached reclaim child.

        The step queues terminal directories older than 30 days and deletes terminal rows older than 90 days whose
        directory is already gone; the disk deletion itself waits for ``oc.sh room bookkeeping reclaim``. Nothing here
        takes ``fcntl.flock``, ``os.unlink`` or ``shutil.rmtree``, so a slow disk never stalls a keeper pass."""
        from .prog.bookkeeping import Bookkeeping
        bookkeeping = Bookkeeping(self.store)
        step = bookkeeping.prune_journals_step(now, after=after)
        if Bookkeeping.reclaim_pending(self.store) and getattr(self.store, "path", None) is not None:
            self._maybe_spawn_bookkeeping_reclaim(now)
        return step

    def _bookkeeping_reclaim_paths(self) -> tuple[Path, Path]:
        folder = Path(Path(self.store.path).parent)
        return (folder / f"{BOOKKEEPING_RECLAIM}.json", folder / f"{BOOKKEEPING_RECLAIM}.log")

    def _bookkeeping_reclaim_witness(self) -> dict | None:
        """The reclaim child's process witness, as the keeper that spawned it wrote it beside the store."""
        if getattr(self.store, "path", None) is None:
            return None
        try:
            path = Path(Path(self.store.path).parent) / f"{BOOKKEEPING_RECLAIM}.json"
            return json.loads(path.read_text())
        except (OSError, ValueError):
            return None

    def _bookkeeping_reclaim_alive(self) -> bool:
        """Whether an earlier reclaim child still runs, by its in-memory handle or its recorded witness."""
        claim = self.bookkeeping_reclaim
        if claim is None:
            return False
        proc = claim.get("proc")
        if proc is not None:
            return proc.poll() is None
        return return_actions.claimant_alive(claim) is True

    def _maybe_spawn_bookkeeping_reclaim(self, now: float) -> None:
        """Start at most ONE detached ``oc.sh room bookkeeping reclaim`` child; never wait on it, never delete here.

        The child opens this same store through ``OC_ENGINE_DIR`` and deletes inside its own budget; the witness beside
        the store (pid, start tick, boot id) is what keeps a restarted keeper from starting a second one."""
        if self._bookkeeping_reclaim_alive():
            return
        witness, log = self._bookkeeping_reclaim_paths()
        launcher = self.world.get("bookkeeping_launcher") or LAUNCHER
        with log.open("wb", buffering=0) as out:
            proc = subprocess.Popen(
                ["bash", launcher, "room", "bookkeeping", "reclaim", "--limit", "32", "--budget-s", "10"],
                stdout=out, stderr=out, stdin=subprocess.DEVNULL, start_new_session=True,
                env={**os.environ, STORE_DIR_ENV: str(witness.parent)})
        claim = {**(return_actions._witness(proc.pid) or {"pid": proc.pid, "start": None}), "at": now,
                 "log": str(log)}
        part = witness.with_name(witness.name + ".tmp")
        part.write_text(json.dumps(claim))
        os.replace(part, witness)
        self.bookkeeping_reclaim = {**claim, "proc": proc}

    # @beacon[
    #   id=engine@Keeper._housekeeping,
    #   slice_labels=opc-engine,opc-stores,
    #   kind=ast,
    #   comment=Runs at most one ready retention step or hourly piece per keeper pass in round-robin across 9 _RetentionSlots (seats:recoveries, meta:sessions, engine:once, engine:events, mail:retention, prog:boom_runs, prog:bookkeeping_items, prog:bookkeeping_journals, alloc:retention) and 6+len(queue_roles) _PieceSlots (seats:queue:<role>, seats:policy, seats:offers, switchboard, meta:history, meta:kinds, prog:boom_blobs); there is NO Marks slot. Bookkeeping, Boom and allocator blob/artifact reclaims queue detached children; zero-delete cycles sleep one hour and errors stay on the heartbeat.,
    # ]
    def _housekeeping(self, now: float) -> dict:
        """Run the next ready retention step or hourly piece (at most one per pass); errors stay on the heartbeat."""
        count = len(self._hk_slots)
        for offset in range(count):
            idx = (self._hk_cursor + offset) % count
            slot = self._hk_slots[idx]
            if slot.ready(now):
                self._hk_cursor = (idx + 1) % count
                return slot.run(now)
        return {"did": [], "errors": []}

    # ------------------------------------------------------------------ hidden

    def _step(self, report: dict, name: str, work) -> None:
        self.step_now = name   # a capture taken while this step runs names it
        try:
            said = work()
        except StaleBuildError:
            # W5-B.6: a breaking floor is not a step failure to retry. It leaves _step() and _beat() for Keeper.run,
            # which closes the store and exits 75 (no systemd restart ahead of the cutover order).
            raise
        except Exception as error:  # noqa: BLE001 — a step that fails is reported and runs again next pass
            report["errors"].setdefault(name, []).append(f"{type(error).__name__}: {' '.join(str(error).split())[:300]}")
            return
        finally:
            self.step_now = None
        if isinstance(said, dict):   # Seats' own report: what it did and its parts' errors
            report["errors"].setdefault(name, []).extend(said.get("errors") or [])
            if not report["errors"][name]:
                report["errors"].pop(name)
            said = said.get("did") or []
        lines = [s for s in (said if isinstance(said, list) else [said]) if s]
        if lines:
            report["steps"][name] = lines

    # @beacon[
    #   id=engine@Keeper._beat,
    #   slice_labels=opc-engine,opc-engine-check,
    #   kind=ast,
    #   comment=The one writer of the engine_heartbeat row (id=1), twice a pass: started_at with ended_at NULL as the pass starts, ended_at as it ends, with steps and errors as JSON. Everything that supervises the loop reads this row; nothing else writes it.,
    # ]
    def _beat(self, started: float, ended: float | None, report: dict) -> None:
        with self.store.write("engine") as tx:
            tx.execute("INSERT INTO engine_heartbeat(id, pass, started_at, ended_at, pid, steps, errors) "
                       "VALUES (1,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET pass=excluded.pass, "
                       "started_at=excluded.started_at, ended_at=excluded.ended_at, pid=excluded.pid, "
                       "steps=excluded.steps, errors=excluded.errors",
                       (self.number, started, ended, os.getpid(),
                        json.dumps(report["steps"], ensure_ascii=False, sort_keys=True),
                        json.dumps(report["errors"], ensure_ascii=False, sort_keys=True)))


def line(report: dict) -> str:
    """One pass in one line (the service's journal, ``oc.sh engine pass``)."""
    bits = [f"pass {report['pass']}"]
    for name, said in (report.get("steps") or {}).items():
        bits.append(f"{name}: " + "; ".join(said))
    for name, errors in (report.get("errors") or {}).items():
        bits.append(f"⚠️ {name}: " + "; ".join(errors))
    return " · ".join(bits)


def _watched(store) -> set:
    """The sessions the Switchboard's live watches target (Meta tracks them: §6)."""
    return {w["target"] for w in watches.live(store) if w.get("target")}


def _open_work(store, program: str) -> bool:
    """Whether a program has an open watch or a live commitment: ``conductor.gone`` asks it (§6, §20)."""
    core = watches._core(program)
    return bool(commitments.live(store, program)) or any(core and watches._core(w.get("program")) == core
                                                         for w in watches.live(store))


def _quiet(read):
    try:
        return read()
    except Exception:  # noqa: BLE001 — no boot time: no reboot re-wake
        return None
