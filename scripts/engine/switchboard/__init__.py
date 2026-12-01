"""The Switchboard (spec [ap:VXED27] Part B, §10–§20): the engine's acting module.

What a caller learns (the same from Python and from ``oc.sh switchboard``, ``scripts/oc_switchboard.py``):

    sb = Switchboard(store, seats, meta)          # Switchboard.open() on the live store
    sb.watch(target, owner=None, program=None, group=None, by=None, mirror=False)   # a row that outlives its waiter
    with waiting(target, by=None): …              # one oc_seat.sh wait's own mirrored row (§18), best-effort, quiet
    sb.commit(program, after=, start=, agent=, command="quick", by=)  # a commitment armed on the watch of `after`
    sb.confirm(id, by=) · sb.cancel(id, by=, why=) · sb.resume(id, ruling=, by=)
    sb.status(program=None, since=None, mirror=False)
    sb.off(by=, why=, program=None) · sb.on(by=, why=, program=None)  # P12's switch (opting a program in is S1's)
    sb.step(now) · sb.settle(key) · sb.housekeeping(now)               # the keeper's

What it hides: its tables (``sb_*``, one store), the journal cursor, the rules file and its closed lists (``rules``,
``checks``, ``actions``), the commitments' life, once-only actions, the digest, the mirror node, unit 1's Manager on
duty's watches (``watches``) now fed by Meta's events, and the death signals (``death``). Owners are addresses, resolved
when they are needed: ``conductor:[ap:P]`` through Meta, ``manager`` and ``role:…`` through Seats, ``session:‹id›``.

Imports: the Store, the Door, Seats and Meta (§9), never the keeper.
"""
from __future__ import annotations

import json
import re
import time

from workflowy_invocation import missed_since, pass_mark

from ..store import Store
from . import actions, checks, commitments, death, digest, mirror
from . import rules as _rules
from . import watches
from .watches import cause

__all__ = ["Switchboard", "cause", "SwitchboardError", "waiting"]

CURSOR_SCHEMA = ("sb.cursor", (("CREATE TABLE sb_cursor(name TEXT PRIMARY KEY, value TEXT, at REAL NOT NULL)",),))
SWITCH_SCHEMA = ("sb.switch", (("CREATE TABLE sb_switch(scope TEXT PRIMARY KEY, off INTEGER NOT NULL DEFAULT 0, "
                                "opted_in INTEGER NOT NULL DEFAULT 0, by TEXT, at REAL, why TEXT)",),))
EVENTS_PER_PASS = 500
LABEL = "Switchboard"


class SwitchboardError(ValueError):
    """A verb refused: nothing changed."""


def _core(handle) -> str | None:
    return commitments.core(handle)


def ensure(store: Store) -> None:
    watches.ensure(store)
    commitments.ensure(store)
    actions.ensure(store)
    digest.ensure(store)
    mirror.ensure(store)
    store.schema(*CURSOR_SCHEMA)
    store.schema(*SWITCH_SCHEMA)


# @beacon[
#   id=engine-sb@Switchboard,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=The Switchboard (spec VXED27 §10-§20): verbs watch, commit, confirm, cancel, resume, status and the off switch, the same from Python and oc.sh switchboard; step(now) is the keeper's pass after Meta's look: MATCH the journal events since its cursor against the watches (the Manager on duty's, fed by Meta's events; mirrored waits' would-have doorbells) and the rules (conductor_gone; a commitment's rule with its checks, acted once or would-have when the program is not opted in or the switch is off), the deferred turn ends, the hang check, then TELL (reconcile settled wakes, mirror nodes).,
# ]
class Switchboard:
    """The acting module on one store. ``world`` (tests) replaces what it reaches outside the store: Meta's answers
    come from ``meta``; ``ring``/``settle``/``classify`` (the Manager on duty's rings), ``restarts``/``stall`` (the
    death signals), ``note``/``admission``/``context`` (checks), ``door`` (the mirror's capture door),
    ``sessions_on``/``runner`` (a start)."""

    def __init__(self, store: Store, seats=None, meta=None, *, rules=None, world: dict | None = None):
        self.store = store
        self.seats = seats
        self.meta = meta
        self.world = dict(world or {})
        self._rules = rules
        self.digest = digest.Digest(store, meta)
        self.hang_checked: dict[str, float] = {}
        self.watches = watches.Watches(store, seats, meta)

    @classmethod
    def open(cls, **kw) -> "Switchboard":
        from ..meta import Meta
        from ..seats import Seats
        store = Store.open()
        seats = Seats(store)
        return cls(store, seats, Meta(store, seats), **kw)

    @property
    def rules(self) -> _rules.Rules:
        if self._rules is None:
            self._rules = _rules.load()
        return self._rules

    # ================================================================== the verbs

    def watch(self, target: str, *, owner: str | None = None, program: str | None = None, group: str | None = None,
              by: str | None = None, mirror: bool = False, now: float | None = None) -> dict:
        """'Wake my seat when this ends': a row that outlives its waiter. Stage 1 (a program not opted in) mirrors it:
        the pass records what it would have done and wakes nobody. ``mirror``: a waiter's own row (``oc_seat.sh
        wait``, §18; ``target`` a session or a socket ``[ap:S]``), mirrored in every stage: its waiter wakes itself."""
        ensure(self.store)
        owner = owner or self.owner_of(by)
        program = program or self._program_of(target, by)
        mode = "mirror" if mirror or not self.opted_in(program) else "deliver"
        return watches.open_row(self.store, target=target, program=program, owner=owner, mode=mode, group=group,
                                by=by, now=now)

    def unwatch(self, watch_id: int, *, now: float | None = None) -> dict | None:
        return watches.close_row(self.store, watch_id, now=now)

    def commit(self, program: str, *, after: str, start: str, agent: str, command: str = "quick",
               rule: str = "author_to_worker", by: str | None = None, now: float | None = None) -> dict:
        """A commitment armed on the watch of ``after`` (the author's session): when it lands clear and every check
        passes, ``start`` is started on ``agent``; refused while another live commitment targets that socket (P9)."""
        ensure(self.store)
        if rule not in self.rules.rules or self.rules.rules[rule].needs != "commitment":
            raise SwitchboardError(f"{rule!r} is not a rule a commitment arms")
        if command not in ("quick", "dispatch"):
            raise SwitchboardError(f"--command is quick or dispatch, not {command!r}")
        socket = f"[ap:{_core(start)}]"
        argv = [command, "--agent", agent, "--socket", socket, "--program", program, "--no-wait"]
        author = None
        try:
            author = self.meta.session(after).socket if self.meta is not None else None
        except Exception:  # noqa: BLE001 — unknown author socket: report_landed then fails, waking the Conductor
            author = None
        w = self.watch(after, owner=f"conductor:{program}", program=program, by=by, now=now)
        try:
            c = commitments.make(self.store, program=program, socket=socket, watch=w["id"], agent=agent, command=argv,
                                 made_by=by, rule=rule, fingerprint=self._fingerprint(socket), now=now,
                                 body={"after": after, "author_socket": author})
        except commitments.CommitmentError as refused:
            raise SwitchboardError(str(refused)) from None
        return c

    def confirm(self, cid, *, by: str | None = None, now: float | None = None) -> dict:
        return self._verb(commitments.confirm, cid, by=by, now=now)

    def cancel(self, cid, *, by: str | None = None, why: str | None = None, now: float | None = None) -> dict:
        return self._verb(commitments.cancel, cid, by=by, why=why, now=now)

    def resume(self, cid, *, ruling: str, by: str | None = None, now: float | None = None) -> dict:
        return self._verb(commitments.resume, cid, ruling=ruling, by=by, now=now)

    def status(self, program: str | None = None, *, since: float | None = None, mirror: bool = False) -> dict:
        ensure(self.store)
        c = _core(program)
        rows = [w for w in watches.live(self.store) if not c or _core(w.get("program")) == c]
        events = [e for e in self.store.events(since=since if since is not None else time.time() - 3600)
                  if not c or _core(e.get("program")) == c]
        out = {"switch": self.switch(program), "commitments": commitments.live(self.store, program),
               "watches": [w for w in rows if not mirror or w.get("mode") == "mirror"], "events": events,
               "digest": digest.queued(self.store, program)}
        if mirror:
            out["mirror"] = self._mirror_measure(c, since)
        return out

    def off(self, *, by: str, why: str, program: str | None = None, now: float | None = None) -> dict:
        return self._set_switch(program, off=1, by=by, why=why, now=now)

    def on(self, *, by: str, why: str, program: str | None = None, now: float | None = None) -> dict:
        if program is not None:   # opting one program into stage 2 is S1's (§18): refused until it is built
            raise SwitchboardError("on --program (stage 2, opting a program in) is not built yet: S1 builds it")
        return self._set_switch(program, off=0, by=by, why=why, now=now)

    def switch(self, program: str | None = None) -> dict:
        """The switch as it reads for a program: off globally or for it, and whether it is opted in."""
        ensure(self.store)
        rows = {r["scope"]: dict(r) for r in self.store.read("SELECT * FROM sb_switch")}
        glob, mine = rows.get("*") or {}, rows.get(_core(program) or "") or {}
        return {"off": bool(glob.get("off") or mine.get("off")), "opted_in": bool(mine.get("opted_in")),
                "why": (mine if mine.get("off") else glob).get("why"), "by": (mine if mine.get("off") else glob).get("by")}

    def opted_in(self, program: str | None) -> bool:
        return bool(program) and self.switch(program)["opted_in"]

    def owner_of(self, session: str | None) -> str:
        """The caller's address (§10): a program's current Conductor → conductor:[ap:P]; a Manager → manager; any
        other session → session:‹id›."""
        if not session:
            return "manager"
        try:
            view = self.meta.session(session)
        except Exception:  # noqa: BLE001 — an unread caller is itself: its own session
            return f"session:{session}"
        if view.place == "MANAGER":
            return "manager"
        if view.program:
            try:
                if (self.meta.program(view.program).conductor or {}).get("session") == session:
                    return f"conductor:{view.program}"
            except Exception:  # noqa: BLE001
                pass
        return f"session:{session}"

    # ================================================================== the keeper's step (§15)

    def step(self, now: float | None = None, *, world: dict | None = None) -> dict:
        now = time.time() if now is None else now
        world = {**self.world, **(world or {})}
        ensure(self.store)
        report: dict = {"did": [], "errors": []}

        def part(name, work):
            try:
                said = work()
            except Exception as error:  # noqa: BLE001 — one part's failure never stops another (D0 §5)
                report["errors"].append(f"{name}: {type(error).__name__}: {' '.join(str(error).split())[:240]}")
                return
            report["did"].extend(s for s in (said if isinstance(said, list) else [said]) if s)

        part("reconcile", lambda: actions.reconcile(self.store, now))
        events, last = self._events()
        matched, held = None, None
        for e in events:                                   # MATCH, then CHECK and ACT, one event at a time
            mark = pass_mark()
            part(f"event {e['id']}", lambda e=e: self._match(e, now, world))
            if missed_since(mark):   # a rule read for it and could not reach Workflowy (the keeper's deadline): never
                held = e["id"]       # decided from that; it and the events after it are matched again next pass
                report["errors"].append(f"events from {held} wait for the next pass: Workflowy could not be reached")
                break
            matched = e["id"]
        duty = self.watches.step(now, events, world=world)   # the Manager on duty's watches, on Meta's events (§19):
        report["did"].extend(duty.get("did") or [])         # read from Meta's index, each taken once per watch
        report["errors"].extend(duty.get("errors") or [])
        if held is not None:                               # the cursor stops before the held event
            if matched is not None:
                self._set_cursor("events", matched, now)
        elif last is not None:                             # after every reader took them: a crash replays, never skips
            self._set_cursor("events", last, now)
        part("hang", lambda: self._hang_check(now, world))
        part("tell", lambda: self._tell(now, world))
        return report

    def settle(self, key: str) -> str:
        """A start's intent left by a crash (the keeper's first step routes ``sb:start_seat:`` keys here)."""
        return actions.settle_start(self.store, key, sessions_on=self.world.get("sessions_on"))

    def housekeeping(self, now: float | None = None) -> str:
        return self.watches.housekeeping(now)

    # ------------------------------------------------------------------ MATCH · CHECK · ACT

    def _events(self) -> tuple[list[dict], int | None]:
        rows = self.store.read("SELECT value FROM sb_cursor WHERE name='events'")
        if not rows:   # a first pass starts at the journal's end: history is never acted on
            top = self.store.read("SELECT MAX(id) AS id FROM engine_events")
            return [], int(top[0]["id"] or 0) if top else 0
        since = int(rows[0]["value"] or 0)
        found = self.store.read("SELECT * FROM engine_events WHERE id > ? ORDER BY id LIMIT ?",
                                (since, EVENTS_PER_PASS))
        if not found:
            return [], None
        out = []
        for r in found:   # Store.events' shape: the columns, then the body's fields
            body = json.loads(r["body"]) if r["body"] else {}
            out.append({**{k: r[k] for k in ("id", "at", "kind", "module", "program", "session", "subject")},
                        **{k: v for k, v in body.items() if k not in ("id", "at", "kind", "module")}})
        return out, out[-1]["id"]

    def _set_cursor(self, name: str, value, now: float) -> None:
        with self.store.write("sb") as tx:
            tx.execute("INSERT INTO sb_cursor(name, value, at) VALUES (?,?,?) ON CONFLICT(name) DO UPDATE SET "
                       "value=excluded.value, at=excluded.at", (name, str(value), now))

    def _match(self, e: dict, now: float, world: dict) -> list[str]:
        said = []
        if e["kind"] == "seat.ended":
            said += self._doorbells(e, now)
            said += self._commitments(e, now, world)
        for rule in self.rules.for_kind(e["kind"]):
            if rule.name == "conductor_gone":
                said += self._conductor_gone(rule, e, now, world)
        return said

    def _doorbells(self, e: dict, now: float) -> list[str]:
        """Rule doorbell: a mirrored (or delivered) watch on this session. Stage 1 records the wake it would have
        made; stage 2's delivery is S1's."""
        rule = self.rules.rules.get("doorbell")
        said = []
        for w in watches.live(self.store):
            if watches.on_duty(w) or rule is None or not _waits_on(w, e):
                continue
            why = ("mirrored (stage 1)" if w.get("mode") == "mirror" else
                   "switched off" if self.switch(w.get("program"))["off"] else "delivery is stage 2's (S1)")
            done = actions.would(self.store, "wake", event=e["id"], rule=f"doorbell:{w['id']}", program=w.get("program"),
                                 target=self._resolve(w.get("owner")), why=why, now=now)
            if done:
                said.append(f"{w.get('program') or w['target']}: would have woken {w.get('owner')} ({why})")
        return said

    def _commitments(self, e: dict, now: float, world: dict) -> list[str]:
        said = []
        for c in commitments.live(self.store):
            if c["state"] != "armed" or c.get("after") != e.get("session"):
                continue
            rule = self.rules.rules.get(c["rule"])
            ctx = checks.Ctx(self.store, self.meta, now, e, c, c["program"], world)
            failed, check = checks.run(rule.require, ctx)
            off = self.switch(c["program"])["off"]
            if failed is None and (off or not self.opted_in(c["program"])):
                why = "switched off" if off else "the program is not opted in (stage 1)"
                actions.would(self.store, "start_seat", event=e["id"], commitment=c["id"], program=c["program"],
                              target=f"[ap:{c['socket']}]", why=why, now=now)
                said.append(f"{c['label']}: would have started [ap:{c['socket']}] ({why})")
            elif failed is None:
                row = actions.intend(self.store, "start_seat", event=e["id"], commitment=c["id"],
                                     program=c["program"], target=f"[ap:{c['socket']}]", now=now)
                if row:
                    got = actions.start_seat(self.store, row, c, sessions_on=world.get("sessions_on"),
                                             runner=world.get("runner"), now=now)
                    state = "fired" if got["state"] == "done" else "failed"
                    commitments.change(self.store, c["id"], state, reason=f"start {got['state']}", now=now)
                    if got["state"] == "done":
                        digest.add(self.store, c["program"], self.rules.text(
                            rule.text, time=time.strftime("%H:%M", time.gmtime(now)), author=c.get("author_socket"),
                            target=f"[ap:{c['socket']}]", agent=c.get("agent"), commitment=c["label"]), now=now)
                    said.append(f"{c['label']}: start {got['state']}")
            else:
                commitments.change(self.store, c["id"], "held" if failed == "report_says_clear" else "failed",
                                   reason=f"{failed}: {check.found}", now=now)
                text = self.rules.text(rule.fail_text, author=c.get("author_socket") or c.get("after"),
                                       target=f"[ap:{c['socket']}]", check=failed, found=check.found)
                owner = f"conductor:{c['program']}"
                if off or not self.opted_in(c["program"]):
                    actions.would(self.store, "wake", event=e["id"], commitment=c["id"], program=c["program"],
                                  target=self._resolve(owner), why=f"{failed} failed; not opted in or switched off",
                                  now=now)
                else:
                    self._wake(owner, text, event=e["id"], commitment=c["id"], program=c["program"], now=now)
                said.append(f"{c['label']}: {failed} failed ({check.found})")
        return said

    # @beacon[
    #   id=engine-sb@conductor_gone,
    #   slice_labels=opc-engine,
    #   kind=ast,
    #   comment=Rule conductor_gone (spec VXED27 §12, §17, §20): a turn end or Meta's conductor.gone in a program with no live Conductor (no_live_conductor: the index, then a fresh read; open work; never on UNKNOWN) tells the Manager on duty once per gone tenure (text nobody_home with the cause, what is in flight and the command that seats one, classed by the delivery table) and holds the landing as digest rows for the next Conductor's first message (While nobody was here:). Never stopped by the off switch.,
    # ]
    def _conductor_gone(self, rule, e: dict, now: float, world: dict) -> list[str]:
        program = e.get("program")
        if not program or (e["kind"] == "seat.ended" and not self._open_work(program)):
            return []
        ctx = checks.Ctx(self.store, self.meta, now, e, None, program,
                         {**world, "open_work": self._open_work})
        failed, check = checks.run(rule.require, ctx)
        if failed is not None:
            return []
        view = self.meta.program(program)
        gone = next((t for t in sorted(view.tenures, key=lambda t: -int(t.get("number") or 0)) if t.get("session")),
                    {})
        what, held = self._landing(e)
        if held:
            digest.add(self.store, program, held, held=True, now=now)
        cause_ = e.get("cause") or death.stop_cause(gone.get("session") or "", now, death.restarts(world)) or \
            "its session ended or is gone"
        row = actions.intend(self.store, "wake", event=None, rule=f"conductor_gone:{_core(program)}:"
                                                                  f"{gone.get('number') or 0}", program=program,
                             target="manager", now=now)
        if row is None:
            return [f"{program}: nobody home (told already); held: {what}"]
        flight = "; ".join(f"{r.socket} ({r.line or '?'} · Leg {r.leg or '?'})" for r in view.running) or "nothing"
        text = self.rules.text(rule.text, what=what, program=program, cause=cause_, flight=flight,
                               command=f'oc.sh launch "{program}" --resume --model ‹provider/model›')   # [ap:2QSGA4] 3:
        # oc_launch has no default model, so the Manager fills the model in
        try:
            got = self.seats.deliver("manager", text, label=LABEL, key=row["key"], sender=LABEL, kind="seat.gone")
            receipt = {"state": got.state, "session": got.session, "class": getattr(got, "cls", None)}
            actions.finish(self.store, row, "failed" if got.state in ("refused", "uncertain") else "done",
                           receipt=receipt, now=now)
        except Exception as error:  # noqa: BLE001 — recorded; the Manager learns of it through the next ring
            actions.finish(self.store, row, "failed", evidence={"error": f"{type(error).__name__}: {error}"[:300]},
                           now=now)
            raise
        return [f"{program}: nobody home ({cause_}): the Manager on duty told; held: {what}"]

    def _landing(self, e: dict) -> tuple[str, str | None]:
        """What the event brought, and the line held for the next Conductor (a landing, or a turn end)."""
        socket = e.get("subject")
        if e["kind"] == "seat.ended" and socket:
            try:
                s = self.meta.socket(f"[ap:{_core(socket) or socket}]")
                if s.status in ("done", "continues", "partial"):
                    what = f"[ap:{_core(s.handle)}] landed ({s.status}{': ' + s.heading if s.heading else ''})"
                    return what, what
            except Exception:  # noqa: BLE001 — named as a turn end instead
                pass
        if e["kind"] == "seat.ended":
            what = f"{e.get('session')} ended its turn ({e.get('phase')})"
            return what, what
        return f"its Conductor {e.get('session')} is gone", None

    def _wake(self, owner: str, text: str, *, event, program, commitment=None, rule=None, now=None) -> dict | None:
        row = actions.intend(self.store, "wake", event=event, commitment=commitment, rule=rule, program=program,
                             target=owner, now=now)
        if row is None:
            return None
        session = self._resolve(owner)
        if not session:
            return actions.finish(self.store, row, "failed", evidence={"why": f"{owner} resolves to nobody"}, now=now)
        text, taken = self.digest.attach(session, text, program=program)
        got = actions.wake(self.store, self.seats.door, row, session, text, label=LABEL, now=now)
        taken((got.get("receipt") or {}).get("state"), row["key"])
        return got

    def _resolve(self, owner: str | None) -> str | None:
        """An owner address → the session it names now (None: nobody)."""
        owner = str(owner or "")
        try:
            if owner.startswith("conductor:"):
                return (self.meta.program(owner.split(":", 1)[1]).conductor or {}).get("session")
            if owner.startswith("session:"):
                return owner.split(":", 1)[1]
            if owner == "manager" or owner.startswith("role:"):
                held = self.seats.resolve(owner.split(":", 1)[-1] if owner.startswith("role:") else owner).holder
                return held.session if held else None
        except Exception:  # noqa: BLE001 — unresolved: nobody, said in the record
            return None
        return None

    # ------------------------------------------------------------------ HANG · TELL

    def _hang_check(self, now: float, world: dict) -> list[str]:
        """Each watched target that reads busy is read for a hang at most once per HANG_EVERY; a hang rings once per
        stall, batch (the delivery table classes seat.stalled; a heuristic never goes at once)."""
        said = []
        for w in watches.live(self.store):
            target = w.get("target")
            if not target or not watches.on_duty(w) or (w.get("mark") or {}).get("hang_rang"):
                continue
            if now - self.hang_checked.get(target, 0) < death.HANG_EVERY:
                continue
            try:
                if self.meta.session(target).state.value != "busy":
                    continue
            except Exception:  # noqa: BLE001 — unknown: nothing decided
                continue
            self.hang_checked[target] = now
            found = death.stalled(target, now, world)
            if found and found.get("stalled"):
                said.append(self.watches.ring_hang(w, found, now, world))
        return said

    def _tell(self, now: float, world: dict) -> list[str]:
        door = world.get("door")
        programs = {c["program"] for c in commitments.live(self.store)}
        programs |= {r["program"] for r in self.store.read("SELECT program FROM sb_mirror")}
        delivered = [w for w in watches.live(self.store) if w.get("mode") == "deliver" and w.get("owner") != "manager"]
        programs |= {w["program"] for w in delivered if w.get("program")}
        said = []
        for p in sorted(x for x in programs if x):
            said.append(mirror.write(self.store, p, door=door or mirror.WorkflowyDoor(),
                                     watches=[w for w in delivered if _core(w.get("program")) == _core(p)], now=now))
        return said

    # ------------------------------------------------------------------ hidden

    def _verb(self, fn, cid, **kw) -> dict:
        ensure(self.store)
        try:
            return fn(self.store, cid, **kw)
        except commitments.CommitmentError as refused:
            raise SwitchboardError(str(refused)) from None

    def _set_switch(self, program, *, off: int, by: str, why: str, now: float | None) -> dict:
        ensure(self.store)
        scope = _core(program) or "*"
        with self.store.write("sb") as tx:
            tx.execute("INSERT INTO sb_switch(scope, off, by, at, why) VALUES (?,?,?,?,?) ON CONFLICT(scope) DO UPDATE "
                       "SET off=excluded.off, by=excluded.by, at=excluded.at, why=excluded.why",
                       (scope, off, by, time.time() if now is None else now, why))
        return self.switch(program)

    def _program_of(self, target: str, by: str | None = None) -> str | None:
        """A watch's program: its target session's; for a socket ``[ap:S]`` its waiter's (Meta's index, never a note
        read for a row)."""
        try:
            if self.meta is None:
                return None
            if _core(target):
                return self.meta.session(by).program if by else None
            return self.meta.session(target).program
        except Exception:  # noqa: BLE001
            return None

    def _open_work(self, program: str) -> bool:
        c = _core(program)
        return bool(commitments.live(self.store, program)) or any(
            c and _core(w.get("program")) == c for w in watches.live(self.store))

    def _fingerprint(self, socket: str) -> str | None:
        import hashlib
        try:
            note = checks._note(checks.Ctx(self.store, self.meta, 0, world=self.world), socket)
        except Exception:  # noqa: BLE001 — unread now: target_prompt_present reads it again at fire time
            return None
        return hashlib.sha256(note.encode("utf-8")).hexdigest()

    def _mirror_measure(self, core: str | None, since: float | None) -> dict:
        """P17's measurement: mirrored waits, the wakes the Switchboard would have made, and how many of those came
        within a minute of the wait's own return (the Conductor's own doorbell)."""
        rows = self.store.read("SELECT * FROM sb_watches WHERE mode='mirror' AND opened_at >= ?",
                               (since if since is not None else time.time() - 86400,))
        rows = [watches.view(r) for r in rows if not core or _core(r["program"]) == core]
        woke = {}
        for e in self.store.events(kinds=["action.done"], since=since if since is not None else time.time() - 86400):
            m = re.match(r"doorbell:(\d+)", str(e.get("rule") or ""))
            if e.get("would") and m:
                woke[int(m.group(1))] = e["at"]
        matched = sum(1 for w in rows if w["id"] in woke and w.get("closed_at")
                      and abs(float(w["closed_at"]) - woke[w["id"]]) <= 60)
        return {"waits": len(rows), "would_have_woken": sum(1 for w in rows if w["id"] in woke), "matched": matched,
                "rows": [{"id": w["id"], "target": w.get("target"), "owner": w.get("owner"), "opened": w["opened_at"],
                          "closed": w.get("closed_at"), "would_wake_at": woke.get(w["id"])} for w in rows]}


def _waits_on(w: dict, e: dict) -> bool:
    """A watch waits on this event's session: its target is the session, or (a socket wait's row) ``[ap:S]`` is the
    socket that session is on (Meta's ``subject``, a bare core)."""
    core = _core(w.get("target"))
    return w.get("target") == e.get("session") or bool(core and core == str(e.get("subject") or "").upper())


class Waiting:
    """One wait's mirrored row (``waiting``): ``row`` (None when the engine kept none) and ``close()``, which closes it
    once, quietly, on a store opened for that moment (the wait holds no store open while it waits). Usable as a
    context manager."""

    def __init__(self, row: dict | None = None):
        self.row = row

    def close(self) -> None:
        row, self.row = self.row, None
        if row is None:
            return
        try:
            with Store.open() as store:
                watches.close_row(store, row["id"])
        except Exception:  # noqa: BLE001 — never a reason a wait returns differently: housekeeping closes it later
            pass

    def __enter__(self) -> "Waiting":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


# @beacon[
#   id=engine-sb@waiting,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=Stage 1's row for one oc_seat.sh wait (spec VXED27 §18): a mirrored watch on the wait's target (a session, or a socket [ap:S]), owner the caller's address (by, else the calling session, through Meta), opened as the wait starts and closed by the returned Waiting when it returns, whatever it returns; the pass records the wake it would have made and wakes nobody. Best-effort and quiet: no engine store (never created by a wait), or one that cannot be read or written, leaves the wait exactly as it was.,
# ]
def waiting(target: str | None, *, by: str | None = None) -> Waiting:
    """Open ``target``'s mirrored row for one wait (§18) → a ``Waiting`` to close when the wait returns. Nothing is
    printed or raised: a wait without the engine is exactly the wait it was."""
    try:
        from ..meta import Meta, calling_session
        from ..store import default_path
        if not target or not default_path().exists():
            return Waiting()
        with Store.open() as store:
            return Waiting(Switchboard(store, None, Meta(store)).watch(target, by=by or calling_session(),
                                                                         mirror=True))
    except Exception:  # noqa: BLE001 — the row is stage 1's record of the wait, never a condition of it
        return Waiting()
