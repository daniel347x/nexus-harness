"""Seats, the standing seats core (spec [ap:D0GOY0] §6, §11–§16): who holds each standing role (the inbox, the
allocator, the primary, the watch), and only a handover changes it.

The interface is five verbs, the same from Python and from ``oc.sh standing``: ``holder``, ``deliver``, ``hand_over``,
``done``, ``health``, plus ``step``, Seats' part of the keeper's pass. S-0 built ``holder``, ``hand_over``'s commit
step and ``holds`` (whether a session holds a role now, §14.3). S-A added ``deliver`` with ``resolve`` (addresses,
§12), ``hand_over``'s prepare and tell steps (§14.1), ``stand_down``, and ``health`` from what the store holds (§16).
S-B adds ``done``, the elected role's derived holder (the watch is the inbox's holder while no page holds it), and
``step``: recovery (§14.2), every declared duty through the duty-kind registry (§13), the watch's coverage notice (§16).
S-D adds ``policy`` (§17): the delivery table (``config/delivery.toml``) that classes every message to the Manager on
duty at once · batch · log only, its window, and the Manager's mark of a program Dan is waiting on.

Seats imports the Store and the Door only (§9): never Meta, never the Switchboard.
"""
from __future__ import annotations

import time

from ..door import Door
from ..store import (RETENTION_DELETE_LIMIT, RETENTION_EXAMINE_LIMIT, OnceCancelled, RetentionStep, Store,
                     step_retention_delete)
from . import address, clock, duties, handover, health as _health, policy, queue, recover, tenures
from .address import Delivery, Resolved, ResolveStatus, Unheld
from .clock import Refused
from .handover import Handover
from .health import Health
from .roles import ELECT_FALLBACK, Roles, load
from .tenures import Hold, HandoverConflict, Tenure, TenureConflict, TenureError, TenureNotFound

__all__ = ["Seats", "Tenure", "Hold", "HandoverConflict", "TenureError", "TenureNotFound", "TenureConflict",
           "Handover", "Health", "Delivery", "Resolved",
           "ResolveStatus", "Unheld", "Refused", "Roles", "load", "OnceCancelled"]
KEEP_DAYS = 7   # housekeeping: settled items, finished batches, old deliveries and findings leave the store after this


# @beacon[
#   id=engine-seats@Seats,
#   slice_labels=opc-engine,opc-addressing,
#   kind=ast,
#   comment=Seats' one Python interface over the store, Door and declarations: holder and holds by scope (a program:[ap:P] Conductor tenure and '' standing roles; the elected watch falls back to the inbox), address resolution and role delivery with guard=None forwarded to every Door intent and OnceCancelled re-exported, handover and stand-down, duty completion and health. step runs recovery, the watch's 24-hour step to each item's responsible owner and its OpenCode deadline abort, every existing duty kind and coverage notices, the coverage reading taking the injected index holder liveness (never a host read). Both prune_queue and housekeeping pass the same Store to queue.prune so untransferred Desk offers survive age pruning. Watch dispositions keep their existing holder refusal and classed ingress (oc_steer's program relay, the classifying Manager alert). W2-B P5 injects the mailbox as seats.mail (None by default) for the migrated Seats senders; Seats.deliver itself stays defined for W2-C.,
# ]
class Seats:
    """The standing seats on one store, as the declarations name them."""

    def __init__(self, store: Store, roles: Roles | None = None, door: Door | None = None, *, mail=None):
        self.store = store
        self.roles = roles if roles is not None else load()
        self.door = door if door is not None else Door(store)
        self.mail = mail

    @classmethod
    def open(cls, roles: Roles | None = None) -> "Seats":
        """Seats on the live store (``Store.open()``) and the shipped declarations."""
        return cls(Store.open(), roles)

    def holder(self, role: str, *, scope: str = "") -> Tenure | None:
        """The role's current tenure, or None. An elected role no page holds is held through its fallback (the
        watch: the inbox's holder), so its duties reach whoever holds that now. ``scope`` names a program's
        Conductor tenure (`program:[ap:P]`) or a standing role ('', the default)."""
        found = tenures.holder(self.store, self.roles, role, scope=scope)
        if scope:
            return found
        through = self._through(role)
        if found is None and through is not None:
            return tenures.holder(self.store, self.roles, through)
        return found

    def resolve(self, address_: str, *, meta=None, fresh: bool = False, index_only: bool = False,
                inbox_health: str | None = None, fallback_program: str | None = None) -> Resolved:
        """Resolve any address (standing role, program, socket, or session) through the unified engine resolver."""
        return address.resolve(self, address_, meta=meta, fresh=fresh, index_only=index_only,
                               inbox_health=inbox_health, fallback_program=fallback_program)

    def deliver(self, address_: str, text: str, *, label, key: str | None = None, when: str = "now",
                sender: str | None = None, kind: str | None = None, guard=None) -> Delivery:
        """Send ``text`` to the holder of the role ``address_`` names, once per ``key``, never to a retired holder.
        ``guard`` is the caller's read-only predicate (``None``: unchanged), forwarded to every Door send."""
        return address.deliver(self, address_, text, label=label, key=key, when=when, sender=sender, kind=kind,
                               guard=guard)

    def hand_over(self, role: str, *, to: str | None = None, page: str | None = None, title: str | None = None,
                  agent: str | None = None, carry: str | None = None, expect: int | None = None,
                  ending: str = "handover", starter=None, tell: bool = True, now: float | None = None) -> Handover:
        """End the role's tenure and open the next (prepared from the ladder and the template unless ``to`` is
        given), then tell the predecessor. → the Handover (its new tenure's fields read through it)."""
        return handover.hand_over(self, role, to=to, page=page, title=title, agent=agent, carry=carry, expect=expect,
                                  ending=ending, starter=starter, tell=tell, now=now)

    def stand_down(self, role: str, *, now: float | None = None, tell: bool = True) -> Tenure:
        """End the role's tenure with no successor (the Manager's stop) → the ended tenure."""
        return handover.stand_down(self, role, now=now, tell=tell)

    def done(self, role: str, duty: str, *, session: str, next: float | None = None,  # noqa: A002 — §6's name
             now: float | None = None) -> dict:
        """The holder's report that a wake duty's work is complete (and, optionally, when it is next due, in seconds);
        a session that does not hold the role is refused (``Refused``). → the duty's row."""
        return clock.done(self, role, duty, session=session, next_s=next, now=now)

    def health(self, role: str, *, now: float | None = None, check_host: bool = False, alive=None,
               holder_live=None) -> Health:
        """The role's one reading (``check_host`` adds the holder's liveness from its backend; ``holder_live`` is the
        injected index reading, so askers share one evaluator without a host read)."""
        return _health.health(self, role, now=now, check_host=check_host, alive=alive, holder_live=holder_live)

    def holds(self, role: str, session: str, *, scope: str = "") -> Hold:
        """Whether ``session`` holds ``role`` now (an elected role through its fallback); else the refusal line.
        ``scope`` names a program's Conductor tenure (`program:[ap:P]`) or a standing role ('', the default)."""
        hold = tenures.holds(self.store, self.roles, role, session, scope=scope)
        if scope:
            return hold
        through = self._through(role)
        if hold.current is None and through is not None:
            return Hold("", role, session, hold.tenure, tenures.holder(self.store, self.roles, through))
        return hold

    # @beacon[
    #   id=engine-seats@step,
    #   slice_labels=opc-engine,
    #   kind=ast,
    #   comment=Seats' step in the keeper's pass (§5 step 3): recovery when asked, the watch queue's 24-hour step to each item's responsible owner and the keeper's OpenCode abort at an item's deadline (P3 rev 2.5 E2.5), every declared duty through the existing wake/nudge/batch registry, then the watch's coverage notice, evaluated with the world's injected index holder liveness and never a host read. Each part is caught independently so one role's failure never stops another's; → {did, errors}.,
    # ]
    def step(self, now: float | None = None, *, boot_at: float | None = None, recover_: bool = False,
             world: dict | None = None) -> dict:
        """One pass of Seats' work, including the watch's 24-hour rule and deadline abort, → {"did": [...], "errors":
        [...]}. ``world`` passes each part its test doubles
        (``{"recover": {...}, "batch": {...}, "wake": {...}, "nudge": {...}, "holder_live": the index reading}``)."""
        now = time.time() if now is None else now
        world = dict(world or {})
        world["wake"] = {"boot_at": boot_at, **world.get("wake", {})}
        report: dict = {"did": [], "errors": []}

        def run(name, work):
            try:
                said = work()
            except Exception as error:  # noqa: BLE001 — one part's failure never stops the others
                report["errors"].append(f"{name}: {type(error).__name__}: {' '.join(str(error).split())[:300]}")
                return
            for line in (said if isinstance(said, list) else [said]):
                if line:
                    report["did"].append(line)

        if recover_:
            run("recovery", lambda: recover.step(self, now=now, **world.get("recover", {})))
        if "watch" in self.roles.roles:
            from . import watch
            failed: list[str] = []
            run("watch items", lambda: [f"watch item {n}: 24-hour step, handed on" for n in
                                        watch.escalate(self, at=now, failed=failed)]
                + [f"watch item {n}: the keeper's OpenCode abort at its deadline" for n in
                   watch.final_abort(self, at=now, failed=failed)])
            report["errors"] += [f"watch items: {line}" for line in failed]
        for name, decl in self.roles.roles.items():
            for duty in decl.duties:
                run(f"{name}:{duty.name}", lambda name=name, duty=duty: duties.step(duty.kind)(
                    self, name, duty, now=now, **world.get(duty.kind, {})))
        holder_live = world.get("holder_live")
        run("coverage", lambda: _health.coverage_step(self, now=now, holder_live=holder_live))
        return report

    def queue_roles(self) -> list[str]:
        """Declared roles that carry a queue pruned by ``queue.prune`` (``nudge`` or ``batch`` duties)."""
        return [name for name, decl in self.roles.roles.items()
                if any(d.kind in ("nudge", "batch") for d in decl.duties)]

    def prune_queue(self, role: str, now: float | None = None, *, keep_days: float = KEEP_DAYS) -> str:
        """Prune one role's bounded queue document inside ``queue.edit`` (one piece of a keeper pass); the store goes
        with it, so a batch the Desk may still take is never aged out."""
        now = time.time() if now is None else now
        old = now - keep_days * 86400
        with queue.edit(self.store, role) as doc:
            pruned = queue.prune(doc, old, store=self.store)
        return f"housekeeping: {pruned} closed {role} queue row(s) older than {keep_days:g} days pruned" if pruned else ""

    def prune_policy(self, now: float | None = None, *, keep_days: float = KEEP_DAYS) -> str:
        """Prune cleared ``seats_waits`` marks older than ``keep_days`` (one piece of a keeper pass)."""
        now = time.time() if now is None else now
        old = now - keep_days * 86400
        pruned = policy.prune(self.store, old)
        return f"housekeeping: {pruned} cleared wait mark(s) older than {keep_days:g} days pruned" if pruned else ""

    def prune_offers(self, now: float | None = None) -> str:
        """Remove day-old detached Desk offer folders that no batch row names (P3 E3.1, one piece of a keeper pass)."""
        from . import batch
        removed = batch.prune_offer_folders(self.store, now=now)
        return f"housekeeping: {removed} orphan Desk offer folder(s) pruned" if removed else ""

    def prune_deliveries_step(self, now: float | None = None, *, keep_days: float = KEEP_DAYS,
                              after: tuple[float, int] | None = None,
                              delete_limit: int = RETENTION_DELETE_LIMIT,
                              examine_limit: int = RETENTION_EXAMINE_LIMIT) -> RetentionStep:
        """One bounded indexed step over ``seats_deliveries`` (P3 E3.2): at most 500 non-sending rows older than
        ``keep_days`` deleted from at most 2,000 entries in ``(created_at, rowid)`` order."""
        now = time.time() if now is None else now
        old = now - keep_days * 86400
        address.ensure(self.store)
        with self.store.write("seats") as tx:
            return step_retention_delete(
                tx, table="seats_deliveries", age_expr="created_at", cutoff=old, after=after,
                columns="state", predicate=lambda row: row["state"] is not None and row["state"] != "sending",
                delete_limit=delete_limit, examine_limit=examine_limit,
            )

    def prune_recoveries_step(self, now: float | None = None, *, keep_days: float = KEEP_DAYS,
                              after: tuple[float, int] | None = None,
                              delete_limit: int = RETENTION_DELETE_LIMIT,
                              examine_limit: int = RETENTION_EXAMINE_LIMIT) -> RetentionStep:
        """One bounded indexed step over ``seats_recoveries`` (P3 E3.2): at most 500 rows older than ``keep_days``
        deleted from at most 2,000 entries in ``(at, rowid)`` order."""
        now = time.time() if now is None else now
        old = now - keep_days * 86400
        recover.ensure(self.store)
        with self.store.write("seats") as tx:
            return step_retention_delete(
                tx, table="seats_recoveries", age_expr="at", cutoff=old, after=after,
                delete_limit=delete_limit, examine_limit=examine_limit,
            )

    # @beacon[
    #   id=engine-seats@housekeeping,
    #   slice_labels=opc-engine,opc-stores,
    #   kind=ast,
    #   comment=Seats retention (P3 E3.2 + E3.1): prunes each role queue (prune_queue inside queue.edit, each prune given this store so a batch the Desk may still take is retained), cleared wait marks (prune_policy), day-old unreferenced detached Desk offer folders (prune_offers), and seats_deliveries / seats_recoveries older than KEEP_DAYS in bounded 500-of-2000 indexed (age, rowid) transactions (prune_deliveries_step, prune_recoveries_step) with state <> 'sending' judged inside the deleting transaction; the keeper schedules each piece and step one per pass.,
    # ]
    def housekeeping(self, now: float | None = None, *, keep_days: float = KEEP_DAYS) -> str:
        """Prune what is closed and older than ``keep_days``: each queue's settled items, finished batches and old
        findings (``queue.prune``), cleared wait marks (``policy.prune``), day-old orphan Desk offer folders
        (``prune_offers``), and old deliveries and recovery records drained in bounded 500-of-2,000 indexed steps."""
        now = time.time() if now is None else now
        old = now - keep_days * 86400
        pruned = 0
        for name in self.queue_roles():
            with queue.edit(self.store, name) as doc:
                pruned += queue.prune(doc, old, store=self.store)
        pruned += policy.prune(self.store, old)
        self.prune_offers(now)
        for step_fn in (self.prune_deliveries_step, self.prune_recoveries_step):
            cursor = None
            while True:
                res = step_fn(now, keep_days=keep_days, after=cursor)
                pruned += res.deleted
                if res.exhausted:
                    break
                cursor = res.cursor
        return f"housekeeping: {pruned} closed row(s) older than {keep_days:g} days pruned" if pruned else ""

    def _through(self, role: str) -> str | None:
        decl = self.roles.role(role)
        return ELECT_FALLBACK.get(decl.elect) if decl.how == "elected" else None
