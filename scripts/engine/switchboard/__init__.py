"""The Switchboard (spec [ap:VXED27] Part B, §10–§20): the engine's acting module.

What a caller learns (the same from Python and from ``oc.sh switchboard``, ``scripts/oc_switchboard.py``):

    sb = Switchboard(store, seats, meta)          # Switchboard.open() on the live store
    sb.watch(target, owner=None, program=None, group=None, by=None, mirror=False)   # a row that outlives its waiter
    with waiting(target, by=None): …              # one oc_seat.sh wait's own mirrored row (§18), best-effort, quiet
    sb.commit(program, after=, start=, agent=, command="quick", by=)  # a commitment armed on the watch of `after`
    sb.then_start(program, author_socket, after=None, by=)   # --then-start: the author socket's prompt_for, armed
    sb.confirm(id, by=) · sb.cancel(id, by=, why=) · sb.resume(id, ruling=, by=)
    sb.status(program=None, since=None, mirror=False)
    sb.off(by=, why=, program=None) · sb.on(by=, why=, program=None)  # P12's switch; on --program opts a program in
    sb.step(now) · sb.settle(key) · sb.housekeeping(now)               # the keeper's
    owned_watch_counts() → {session: count}        # one read per Meta batch, through its named read-only seam
    owned_watches(session) → int                  # the same reader narrowed to one session (§18, stage 2)

Stage 2 is opt-in and off by default: no program is delivered to, and no commitment is armed, until ``on --program``
names it (§18, §30.6). Before that every watch is mirrored (stage 1) and ``commit`` refuses.

What it hides: its tables (``sb_*``, one store), the journal cursor, the rules file and its closed lists (``rules``,
``checks``, ``actions``), the commitments' life, once-only actions, the digest, the mirror node, unit 1's Manager on
duty's watches (``watches``) now fed by Meta's events, the death signals (``death``) and the timers (the context
watchdog). Owners are addresses, resolved when they are needed: ``conductor:[ap:P]`` through Meta (a successor in a
dead Conductor's place), ``manager`` and ``role:…`` through Seats, ``session:‹id›`` (its program's Conductor once it
can take no input).

Imports: the Store, the Door, Seats and Meta (§9), never the keeper.
"""
from __future__ import annotations

import json
import os
import re
import time
from functools import partial

from workflowy_invocation import missed_since, pass_mark

from ..seats.address import Resolved, ResolveStatus
from ..seats.clock import RETRY_AFTER   # a refused send is tried again after this, as the role clock's are
from ..store import Store
from . import actions, checks, commitments, death, digest, mirror
from . import return_actions, return_lanes   # U2's return lanes (contract YTGG90 §6.11): this extends actions.ACTIONS
from . import rules as _rules                # and checks.CHECKS before the rules file loads, additively
from . import watches
from .watches import cause

__all__ = ["Switchboard", "cause", "SwitchboardError", "owned_watch_counts", "owned_watches", "waiting"]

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
#   comment=The Switchboard (spec VXED27 §10-§20): verbs watch, commit, then_start, confirm, cancel, resume, status and the switch (on --program opts a program into stage 2; off stops its starts and Conductor wakes, never the Manager's alerts), the same from Python and oc.sh switchboard; step(now) is the keeper's pass after Meta's look: MATCH the journal events since its cursor against the rules (conductor_gone first), the watches (the Manager on duty's, fed by Meta's events; delivered doorbells wake their owner resolved now, mirrored ones record a would-have) and the commitments (author_to_worker: its checks, then the start, or the line that says why, on the author's turn end or when it is armed again; U2's return commitments and watches are consumed by their own registered dispatch, never by these), then TIMERS (the context watchdog, and U2's return_clock case), the hang check and TELL (reconcile settled wakes, mirror nodes); U2's return lanes run as their own part (contract YTGG90 §6.11).,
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
        self.returns = return_lanes.ReturnLanes(self)   # U2's return lanes (contract YTGG90 §6.11)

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
        """'Wake my seat when this ends' (rule doorbell): a row that outlives its waiter. Delivered in a program opted
        into stage 2: when the target's turn ends, its owner, resolved then, is woken once with the landing and the
        digest (§18). Stage 1 (a program not opted in) mirrors it: the pass records what it would have done and wakes
        nobody. ``mirror``: a waiter's own row (``oc_seat.sh wait``, §18; ``target`` a session or a socket ``[ap:S]``),
        mirrored in every stage: its waiter wakes itself."""
        ensure(self.store)
        owner = owner or self.owner_of(by)
        program = program or self._program_of(target, by)
        mode = "mirror" if mirror or not self.opted_in(program) else "deliver"
        return watches.open_row(self.store, target=target, program=program, owner=owner, mode=mode, group=group,
                                by=by, rule="doorbell", now=now)

    def unwatch(self, watch_id: int, *, now: float | None = None) -> dict | None:
        return watches.close_row(self.store, watch_id, now=now)

    def commit(self, program: str, *, after: str, start: str, agent: str, command: str = "quick",
               rule: str = "author_to_worker", by: str | None = None, now: float | None = None) -> dict:
        """A commitment armed on its own watch of ``after`` (the author's session, owner the program's Conductor
        seat): when it lands clear and every check passes, ``start`` is started on ``agent``. Refused while another live
        commitment targets that socket (P9), and in a program not opted into stage 2 (§10: there no commitment fires,
        and an armed one would only hold the socket against the Conductor's own start)."""
        ensure(self.store)
        if rule not in self.rules.rules or self.rules.rules[rule].needs != "commitment":
            raise SwitchboardError(f"{rule!r} is not a rule a commitment arms")
        if command not in ("quick", "dispatch"):
            raise SwitchboardError(f"--command is quick or dispatch, not {command!r}")
        if not self.opted_in(program):
            raise SwitchboardError(f"{program or 'no program'} is not opted into stage 2, so nothing there is started "
                                   f"for its Conductor (oc.sh switchboard on --program \"{program}\" opts it in)")
        socket = f"[ap:{_core(start)}]"
        argv = [command, "--agent", agent, "--socket", socket, "--program", program, "--no-wait"]
        author = None
        try:
            author = self.meta.session(after).socket if self.meta is not None else None
        except Exception:  # noqa: BLE001 — unknown author socket: report_landed then fails, waking the Conductor
            author = None
        w = watches.open_row(self.store, target=after, program=program, owner=f"conductor:{program}", mode="deliver",
                             by=by, rule=rule, now=now)
        try:
            c = commitments.make(self.store, program=program, socket=socket, watch=w["id"], agent=agent, command=argv,
                                 made_by=by, rule=rule, fingerprint=self._fingerprint(socket), now=now,
                                 body={"after": after, "author_socket": author})
        except commitments.CommitmentError as refused:
            self._release({"id": None, "watch": w["id"]}, now)
            raise SwitchboardError(str(refused)) from None
        return c

    # @beacon[
    #   id=engine-sb@then_start,
    #   slice_labels=opc-engine,
    #   kind=ast,
    #   comment=--then-start on oc_seat.sh quick, dispatch and fork: read the author's prompt_for hand-offs, check them before launch and arm one commitment per entry on the author's watch afterwards. A target already armed points to cancel with --why-file F; no words are interpolated into that command.,
    # ]
    def then_start(self, program: str, author_socket: str, *, after: str | None = None, by: str | None = None,
                   now: float | None = None) -> list[dict]:
        """``--then-start`` (§18): the entries of ``author_socket``'s ``prompt_for`` (``{socket, agent, command}``),
        checked; with ``after``, each armed as a commitment (``commit``) → the commitments. Raises SwitchboardError,
        changing nothing, on any refusal; cancellation reasons use the shared file/stdin form."""
        ensure(self.store)
        if not self.opted_in(program):
            raise SwitchboardError(f"{program or 'no program'} is not opted into stage 2: --then-start arms a hand-off "
                                   f"only there (oc.sh switchboard on --program \"{program}\" --why-file F opts it in)")
        entries = self._prompt_for(author_socket)
        for e in entries:
            held = commitments.armed_on(self.store, e["socket"])
            if held:
                raise SwitchboardError(f"{e['socket']} is already armed by {held['label']} ({held['state']}): cancel it "
                                       f"first (oc.sh switchboard cancel {held['id']} --why-file F)")
        if after is None:
            return entries
        return [self.commit(program, after=after, start=e["socket"], agent=e["agent"], command=e["command"], by=by,
                            now=now) for e in entries]

    def _prompt_for(self, socket: str) -> list[dict]:
        """The author socket's ``prompt_for`` (the dispatch schema's: one entry per target, each its ``socket`` and the
        quick ``agent`` started on it), through the one YAML block reader (``oc_common.extract_yaml_block``)."""
        from oc_common import extract_yaml_block
        note = checks._note(checks.Ctx(self.store, self.meta, 0, world=self.world), socket) or ""
        dispatch = (extract_yaml_block(note, "dispatch") or {}).get("dispatch")
        raw = dispatch.get("prompt_for") if isinstance(dispatch, dict) else None
        if raw is None:
            raw = (extract_yaml_block(note, "prompt_for") or {}).get("prompt_for")
        entries = raw if isinstance(raw, list) else [raw] if isinstance(raw, dict) else []
        out = []
        for n, e in enumerate(entries, 1):
            target = _core((e or {}).get("socket")) if isinstance(e, dict) else None
            agent = str((e or {}).get("agent") or "").strip() if isinstance(e, dict) else ""
            command = str((e or {}).get("command") or "quick").strip() if isinstance(e, dict) else "quick"
            if not target or not agent or command not in ("quick", "dispatch"):
                raise SwitchboardError(f"{socket}'s prompt_for entry {n} needs its target socket and its quick agent "
                                       f"(and a command quick or dispatch, if any): it reads {e!r}"[:300])
            out.append({"socket": f"[ap:{target}]", "agent": agent, "command": command})
        if not out:
            raise SwitchboardError(f"{socket} holds no prompt_for: --then-start reads the target socket and its agent "
                                   "from the author's dispatch (prompt_for: - socket: \"[ap:…]\" · agent: …)")
        return out

    def confirm(self, cid, *, by: str | None = None, now: float | None = None) -> dict:
        return self._verb(commitments.confirm, cid, by=by, now=now)

    def cancel(self, cid, *, by: str | None = None, why: str | None = None, now: float | None = None) -> dict:
        got = self._verb(commitments.cancel, cid, by=by, why=why, now=now)
        self._release(got, now)
        return got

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

    # @beacon[
    #   id=engine-sb@switch,
    #   slice_labels=opc-engine,
    #   kind=ast,
    #   comment=P12's switch (spec VXED27 §10, §18, §30.5-§30.6): on --program opts one program into stage 2 (its watches delivered, its commitments armed and fired; no program is opted in by default); off, for every program or one, stops the Switchboard's starts and Conductor wakes at once (looking and recording go on, a landing is queued for the Conductor's next message), never the Manager on duty's rings nor conductor_gone's alert; off names the Conductors that wait on a delivered watch nobody will now ring.,
    # ]
    def off(self, *, by: str, why: str, program: str | None = None, now: float | None = None) -> dict:
        got = self._set_switch(program, off=1, by=by, why=why, now=now)
        c = _core(program)
        got["waiting"] = [{"owner": w.get("owner"), "target": w.get("target"), "program": w.get("program")}
                          for w in watches.live(self.store) if w.get("mode") == "deliver" and not watches.on_duty(w)
                          and (not c or _core(w.get("program")) == c)]
        return got

    def on(self, *, by: str, why: str, program: str | None = None, now: float | None = None) -> dict:
        """The switch on: for every program (``program`` None), or ``program`` opted into stage 2 and on."""
        return self._set_switch(program, off=0, opted_in=1 if program else None, by=by, why=why, now=now)

    def switch(self, program: str | None = None) -> dict:
        """The switch as it reads for a program: off globally or for it, and whether it is opted in."""
        ensure(self.store)
        rows = {r["scope"]: dict(r) for r in self.store.read("SELECT * FROM sb_switch")}
        glob, mine = rows.get("*") or {}, rows.get(_core(program) or "") or {}
        return {"off": bool(glob.get("off") or mine.get("off")), "opted_in": bool(mine.get("opted_in")),
                "why": (mine if mine.get("off") else glob).get("why"), "by": (mine if mine.get("off") else glob).get("by")}

    def opted_in(self, program: str | None) -> bool:
        return bool(program) and self.switch(program)["opted_in"]

    def live(self, program: str | None) -> bool:
        """Stage 2 acts for this program now: it is opted in and the switch is on for it."""
        if not program:
            return False
        sw = self.switch(program)
        return sw["opted_in"] and not sw["off"]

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
        part("starts", lambda: self._settled_starts(now))   # a start settled since its pass: its hand-off, once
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
        part("landings", lambda: self._landings(now))     # held landings whose owner resolves now
        part("deferred_wakes", lambda: self._deferred_wakes(now))   # pre-Door deferred/crashed wakes (index_only)
        part("returns", lambda: self._returns(now, events, world))   # U2's return lanes (contract YTGG90 §6.11)
        part("timers", lambda: self._timers(now, world))
        part("hang", lambda: self._hang_check(now, world))
        part("tell", lambda: self._tell(now, world))
        return report

    def settle(self, key: str) -> str:
        """A start's intent left with no outcome (a lost reply, a crash: the keeper's first step routes
        ``sb:start_seat:`` keys here): settled by its socket's sessions, then its hand-off finished by the one owner.
        A U2-owned action's pending key (contract YTGG90 §6.11) is the narrow skip's instead: a live child is pending;
        a dead one's child is spawned again outside this pass's blocking section, to settle from the receipts, never
        a re-run."""
        if return_actions.owned(self.store, key) is not None:
            return return_actions.settle(self.store, key, alive=self.world.get("alive"))
        said = actions.settle_start(self.store, key, sessions_on=self.world.get("sessions_on"))
        return "; ".join([said, *self._settled_starts(time.time())])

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
        for rule in self.rules.for_kind(e["kind"]):   # first: a landing while nobody is home is held while its watch
            if rule.name == "conductor_gone":         # is still open work
                said += self._conductor_gone(rule, e, now, world)
        if e["kind"] == "seat.ended" and e.get("phase") != "waiting":   # waiting: its own background work resumes it
            said += self._doorbells(e, now)
            said += self._commitments(e, now, world)
        elif e["kind"] == "commitment.changed" and e.get("state") == "armed":
            said += self._rearmed(e, now, world)
        route = self.rules.rules.get(return_lanes.RETURN_WATCH_RULE)   # U2's return watches (contract §6.11): consumed
        if route is not None and e["kind"] in route.when and not (e["kind"] == "seat.ended"   # by their router, never
                                                                  and e.get("phase") == "waiting"):   # also by doorbell
            said += self._return_events(e, now, world)
        return said

    def _return_events(self, e: dict, now: float, world: dict) -> list[str]:
        """U2's return watches (contract YTGG90 §6.11): one handling claim per established completion episode, each to
        its own detached routing child. The pass reads only the store; the child gathers the evidence."""
        said = []
        for w in watches.live(self.store):
            if w.get("rule") != return_lanes.RETURN_WATCH_RULE or watches.on_duty(w):
                continue
            if not return_lanes.waits_on(w, e):
                continue
            try:
                said += self.returns.event(w, e, now, world)
            except Exception as error:  # noqa: BLE001 — one watch's failure never stops another's
                said.append(f"{w.get('program') or w.get('target')}: its return routing failed: "
                            f"{type(error).__name__}: {' '.join(str(error).split())[:160]}")
        return said

    # @beacon[
    #   id=engine-sb@doorbells,
    #   slice_labels=opc-engine,
    #   kind=ast,
    #   comment=Rule doorbell (spec VXED27 §18): a watch on the session, or on the socket, whose turn just ended (never on a waiting end). Mirrored (stage 1, a waiter's own row): the wake it would have made is recorded. Delivered (stage 2): the landing (text.landed) is held on the row and rung (_ring_landing): its owner, resolved now (a successor in a dead Conductor's place), is woken once with it and the digest, and the watch closes on an admitted receipt; an owner that resolves to nobody, or a wake refused before admission, keeps the landing held for the next pass (_landings), never lost to the event cursor; a group (watch --with … --all) wakes at its last member; while the switch is off the landing is queued for the Conductor's next message instead.,
    # ]
    def _doorbells(self, e: dict, now: float) -> list[str]:
        """Rule doorbell (§18) for one turn end: see the beacon. A commitment's own watch is never a doorbell."""
        rule = self.rules.rules.get("doorbell")
        said = []
        for w in watches.live(self.store) if rule is not None else ():
            if watches.on_duty(w) or w.get("rule") not in (None, "doorbell") or not _waits_on(w, e):
                continue
            program = w.get("program")
            if w.get("mode") == "mirror":
                done = actions.would(self.store, "wake", event=e["id"], rule=f"doorbell:{w['id']}", program=program,
                                     target=self._resolve(w.get("owner")).session, why="mirrored (stage 1)", now=now)
                if done:
                    said.append(f"{program or w['target']}: would have woken {w.get('owner')} (mirrored (stage 1))")
                continue
            if w.get("landing"):   # its landing is already held for its owner: rung by _landings, never twice
                continue
            rest = [g for g in watches.live(self.store) if w.get("group") and g.get("group") == w["group"]
                    and g["id"] != w["id"]]
            if rest:
                watches.close_row(self.store, w["id"], now=now)
                said.append(f"{program}: {w['target']} ended; {len(rest)} of its group still to end")
                continue
            blanks = self._ended(e)
            if not self.live(program):
                watches.close_row(self.store, w["id"], now=now)
                actions.would(self.store, "wake", event=e["id"], rule=f"doorbell:{w['id']}", program=program,
                              target=self._resolve(w.get("owner")).session, why="switched off", now=now)
                digest.add(self.store, program, f"{blanks['socket']} landed: {blanks['title']}. {blanks['state']}.",
                           now=now)
                said.append(f"{program}: {w['target']} ended while switched off: told at its Conductor's next message")
                continue
            held = watches.update(self.store, w["id"], landing={"event": e["id"], "rule": f"doorbell:{w['id']}",
                                                                "text": self.rules.text(rule.text, **blanks),
                                                                "digest": f"{blanks['socket']} landed: "
                                                                          f"{blanks['title']}. {blanks['state']}."})
            said.append(self._ring_landing(held, now) or f"{program}: {w['target']} ended: its landing is held "
                                                          f"until {w.get('owner')} can be resolved")
        return said

    # @beacon[
    #   id=engine-sb@ring_landing,
    #   slice_labels=opc-engine,
    #   kind=ast,
    #   comment=A delivered watch's landing, held on its row until its owner takes it (spec VXED27 §18, §20): its owner resolved now (a successor in a dead Conductor's place); while it resolves to nobody (the owner's backend silent, no Conductor seated) the landing stays held and nothing is decided, never a death and never a failed wake; once resolved, woken once with the landing and the digest, and the watch closes on an admitted receipt (delivered or pending) with that receipt kept on the row; a wake refused before admission (nothing sent) stays held and is tried again under the same key after the role clock's RETRY_AFTER; switched off meanwhile, it is queued for the Conductor's next message. _landings rings every held one each pass.,
    # ]
    def _ring_landing(self, w: dict, now: float) -> str | None:
        landing, program = w["landing"], w.get("program")
        if not self.live(program):   # switched off while it was held: told at the Conductor's next message, as off does
            watches.close_row(self.store, w["id"], now=now)
            actions.would(self.store, "wake", event=landing["event"], rule=landing["rule"], program=program,
                          target=w.get("owner"), why="switched off", now=now)
            digest.add(self.store, program, landing["digest"], now=now)
            return f"{program}: {w['target']}'s held landing queued for its Conductor's next message (switched off)"
        if now < float(landing.get("retry_at") or 0):   # refused a moment ago: tried again after RETRY_AFTER
            return None
        session = self._resolve(w.get("owner")).session
        if not session:
            return None
        got = self._wake(w["owner"], landing["text"], event=landing["event"], rule=landing["rule"], program=program,
                         now=now, session=session, again=True)
        state = (got or {}).get("state")
        if state == "refused":   # nothing was sent: held, tried again under the same key
            watches.update(self.store, w["id"], landing={**landing, "retry_at": now + RETRY_AFTER})
            return f"{program}: {w['target']}'s landing held: {session} refused it ({_why(got)})"
        watches.update(self.store, w["id"], state="closed", closed_at=now, landing=None,
                       delivered={**((got or {}).get("receipt") or {}), "action": state or "already woken for it"})
        return f"{program}: {w['target']} ended: woke {w['owner']} ({state or 'already woken for it'})"

    def _landings(self, now: float) -> list[str]:
        """Every delivered watch holding a landing (its owner unresolved, or its wake refused before admission) is rung
        again, each pass, until its owner takes it (_ring_landing)."""
        held = [w for w in watches.live(self.store) if w.get("landing") and w.get("mode") == "deliver"
                and not watches.on_duty(w)]
        return [s for s in (self._ring_landing(w, now) for w in held) if s]

    def _returns(self, now: float, events: list[dict], world: dict) -> list[str]:
        """U2's returns part (contract YTGG90 §6.11): the lanes' own pass work — relay targets read in the timer pass,
        held deliveries re-resolving. Its lines join the report; its per-item issues are named in it."""
        got = self.returns.step(now, events, world=world) or {}
        return [*(got.get("did") or []), *(f"⚠️ {e}" for e in (got.get("errors") or []))]

    def _ended(self, e: dict) -> dict:
        """text.landed's blanks for one turn end: its socket (else its session), the report's status and heading, and
        how the turn ended."""
        sock, title = e.get("subject"), None
        if sock:
            try:
                s = self.meta.socket(f"[ap:{_core(sock) or sock}]")
                title = f"{s.status}{': ' + s.heading if s.heading else ''}"
            except Exception:  # noqa: BLE001 — named by its turn end alone
                title = None
        return {"socket": f"[ap:{_core(sock) or sock}]" if sock else e.get("session"),
                "title": title or "its turn ended",
                "state": f"Its turn ended {e.get('phase') or '?'}" + (f" ({e.get('session')})" if sock else "")}

    def _commitments(self, e: dict, now: float, world: dict) -> list[str]:
        said = []
        for c in commitments.live(self.store):
            if c["state"] == "armed" and c.get("after") == e.get("session"):
                if c["rule"] in return_lanes.RETURN_COMMITMENT_RULES:   # U2's kind never fires on a raw turn end:
                    continue                                            # only its rule, matched on its own target's
                said += self._fire(c, e, e, now, world)                 # completed return (route_action), fires it
        return said

    def _rearmed(self, e: dict, now: float, world: dict) -> list[str]:
        """A commitment armed again (confirm, resume) after its author's turn had ended: its checks run now on that turn
        end (§10), the arming its actions' cause, so each arming acts at most once. U2's return start fires again only
        when its own rule already matched its target's return (``ReturnLanes.rearmed``)."""
        try:
            c = commitments.get(self.store, e.get("subject"))
        except commitments.CommitmentError:
            return []
        if not c or c["state"] != "armed":
            return []
        if c["rule"] in return_lanes.RETURN_COMMITMENT_RULES:   # U2's kind: re-fired only once its rule matched (§6.11)
            return self.returns.rearmed(c, e, now, world)
        ended = [x for x in self.store.events(kinds=["seat.ended"], since=c["made_at"])
                 if x.get("session") == c.get("after") and x.get("phase") != "waiting" and x["id"] < e["id"]]
        if not ended:
            return []
        return self._fire(c, ended[-1], e, now, world)

    # @beacon[
    #   id=engine-sb@fire,
    #   slice_labels=opc-engine,
    #   kind=ast,
    #   comment=One armed commitment on its author's turn end (spec VXED27 §13, §14, §18, §23.1): its rule's checks in order; all pass while the program is live → start_seat once (OC_SB_COMMITMENT), its outcome to the one owner _start_outcome (a doorbell watch on the worker's socket for the Conductor seat, the started_for_you line in the digest and no Conductor wake; a failed start → failed and woken; an unknown outcome waits for its socket's sessions); a failed check → held (report_says_clear), suspended (no_manager_steer_since) or failed, and its Conductor woken naming the check and what it found; while switched off → suspended, the line queued for its next message.,
    # ]
    def _fire(self, c: dict, ended: dict, cause: dict, now: float, world: dict) -> list[str]:
        """``ended``: the author's turn end the checks read; ``cause``: the event its actions are once for."""
        rule = self.rules.rules.get(c["rule"])
        failed, check = checks.run(rule.require, checks.Ctx(self.store, self.meta, now, ended, c, c["program"], world))
        target, author = f"[ap:{c['socket']}]", c.get("author_socket") or c.get("after")
        if not self.live(c["program"]):   # switched off: nothing started, nobody woken; told at its next message
            if failed is None:
                actions.would(self.store, "start_seat", event=cause["id"], commitment=c["id"], program=c["program"],
                              target=target, why="switched off", now=now)
            why = f"the Switchboard was off when {author} landed"
            return self._not_started(c, "suspended", why, self.rules.text("suspended", commitment=c["label"], n=c["id"],
                                                                   why=why), cause, now, wake=False)
        if failed is None:
            row = actions.intend(self.store, "start_seat", event=cause["id"], commitment=c["id"], program=c["program"],
                                 target=target, now=now)
            if row is None:
                return []
            got = actions.start_seat(self.store, row, c, sessions_on=world.get("sessions_on"),
                                     runner=world.get("runner"), now=now)
            return self._start_outcome(c, got, cause["id"], now)
        if failed == "no_manager_steer_since":
            return self._not_started(c, "suspended", f"{failed}: {check.found}", self.rules.text(
                "suspended", commitment=c["label"], n=c["id"], why=f"a Manager's word reached the program "
                                                                    f"({check.found})"), cause, now)
        return self._not_started(c, "held" if failed == "report_says_clear" else "failed", f"{failed}: {check.found}",
                          self.rules.text(rule.fail_text, author=author, target=target, check=failed,
                                          found=check.found), cause, now)

    # @beacon[
    #   id=engine-sb@start_outcome,
    #   slice_labels=opc-engine,
    #   kind=ast,
    #   comment=The one owner of a start's outcome (spec VXED27 §13, §14, §18), whichever path learned it: _fire's own start, or a start settled later by its socket's sessions (a lost reply or a crash: settle, and every pass's _settled_starts, so a settlement the pass after it missed is still finished). Done: the hand-off, once (_handoff). Failed (a start proved not to have happened): the commitment failed and its Conductor woken naming the start, the failed-start disposition. Unknown: nothing yet, never a second start. U2's return commitments are the one dispatcher's own U2 kind (contract YTGG90 §6.11): their done opens the next return watch and queues the factual line, never the default doorbell.,
    # ]
    def _start_outcome(self, c: dict, action: dict, event, now: float) -> list[str]:
        if c["rule"] in return_lanes.RETURN_COMMITMENT_RULES:   # U2's kind of the one settlement dispatcher (§6.11)
            return self.returns.start_outcome(c, action, event, now)
        if action["state"] in ("intended", "would"):   # its outcome unknown: settled by the socket's sessions
            return [f"{c['label']}: its start's outcome is unknown; its socket's sessions settle it"]
        if action["state"] == "done":
            return self._handoff(c, action, now)
        rule = self.rules.rules.get(c["rule"])
        ev = action.get("evidence") or {}
        tail = " ".join(str(ev.get("output") or ev.get("why") or "").split())[-240:]
        return self._not_started(c, "failed", f"start {action['state']}", self.rules.text(
            rule.fail_text, author=c.get("author_socket") or c.get("after"), target=f"[ap:{c['socket']}]",
            check="its start", found=f"exit {ev.get('exit', '?')}: {tail or 'no output'}"), {"id": event}, now)

    def _handoff(self, c: dict, action: dict, now: float) -> list[str]:
        """The arranged hand-off once its start happened, in one transaction, so it is whole or not at all and is never
        done twice: the commitment fired (only from armed), its own watch released, a doorbell watch on the worker's
        socket for the Conductor seat, and the started_for_you line in the digest, saying how the start is known."""
        rule = self.rules.rules.get(c["rule"])
        target, author = f"[ap:{c['socket']}]", c.get("author_socket") or c.get("after")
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
            self._release(c, now)
            watches.open_row(self.store, target=target, program=c["program"], owner=f"conductor:{c['program']}",
                             mode="deliver", by=c["label"], rule="doorbell", now=now)
            digest.add(self.store, c["program"], self.rules.text(
                rule.text, time=time.strftime("%H:%M", time.gmtime(now)), author=author, target=target,
                agent=c.get("agent"), commitment=c["label"]) + how, now=now)
        return [f"{c['label']}: started {target} on {c.get('agent')}; its Conductor is told at its next message"]

    def _settled_starts(self, now: float) -> list[str]:
        """Each armed commitment whose start already has its outcome (a reply lost, a crash: settled since by the
        socket's sessions) is finished here by the one owner, _start_outcome, exactly as its own pass would have."""
        said = []
        for c in commitments.live(self.store):
            if c["state"] != "armed":
                continue
            row = actions.start_of(self.store, c["id"])
            if row is not None and row["state"] not in ("intended", "would"):
                said += self._start_outcome(c, row, row.get("event"), now)
        return said

    def _not_started(self, c: dict, state: str, reason: str, text: str, cause: dict, now: float, *,
              wake: bool = True) -> list[str]:
        """A commitment that did not start: its new state (held and suspended stay live, so P9 keeps the socket; failed
        ends it) and the line that says why to its Conductor: a wake (on_fail wake_owner), or, with ``wake`` False
        (switched off), the same line queued for its next message."""
        commitments.change(self.store, c["id"], state, reason=reason, now=now)
        if state in commitments.ENDED:
            self._release(c, now)
        if wake:
            self._wake(f"conductor:{c['program']}", text, event=cause["id"], commitment=c["id"],
                       program=c["program"], now=now)
        else:
            digest.add(self.store, c["program"], text, now=now)
        return [f"{c['label']}: {state} ({reason})"]

    def _release(self, c: dict | None, now: float | None) -> None:
        """Close a commitment's own watch once no live commitment waits on it."""
        w = (c or {}).get("watch")
        if w and not any(o.get("watch") == w and o["id"] != (c or {}).get("id") for o in commitments.live(self.store)):
            watches.close_row(self.store, int(w), now=now)

    # @beacon[
    #   id=engine-sb@conductor_gone,
    #   slice_labels=opc-engine,
    #   kind=ast,
    #   comment=Rule conductor_gone (spec VXED27 §12, §17, §20): a turn end or Meta's conductor.gone in a program with no live Conductor (no_live_conductor: the index, then a fresh read; open work; never on UNKNOWN) tells the Manager on duty once per gone tenure (text nobody_home with the cause, what is in flight and the command that seats one, through _alert: classed by the delivery table for seat.gone and the program, at once for a program Dan waits on or a critical one) and holds the landing as digest rows for the next Conductor's first message (While nobody was here:). Never stopped by the off switch.,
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
        got = self._alert(row, text, kind="seat.gone", program=program, reply=None, now=now, world=world)
        return [f"{program}: nobody home ({cause_}): the Manager on duty told ({got.get('delivery')}); held: {what}"]

    # @beacon[
    #   id=engine-sb@alert,
    #   slice_labels=opc-engine,
    #   kind=ast,
    #   comment=The Switchboard's alerts to the Manager on duty (conductor_gone's nobody_home, the context watchdog's second firing), through the delivery table's own ingress, the way a watch's ring goes (oc_inbox_agent.alert): classed for its event kind and program (a death of a program Dan waits on or a critical one at once, else the table's class), admitted and held for the primary, who is resolved when the batch is sent; the action finished with the item and its class, or failed with the error. Never the literal manager address to Seats' deliver, which takes no unclassed message.,
    # ]
    def _alert(self, row: dict, text: str, *, kind: str, program: str, reply: str | None, now: float,
               world: dict) -> dict:
        try:
            got = (world.get("alert") or _alert)(text, kind=kind, program=program, sender=LABEL, reply=reply, now=now)
        except Exception as error:  # noqa: BLE001 — recorded; the pass's error says it
            actions.finish(self.store, row, "failed", evidence={"error": f"{type(error).__name__}: {error}"[:300]},
                           now=now)
            raise
        actions.finish(self.store, row, "done", receipt={"class": got.get("delivery"), "item": got.get("n"),
                                                         "to": got.get("to")}, now=now)
        return got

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

    # @beacon[
    #   id=engine-sb@switchboard_wake,
    #   slice_labels=opc-engine,opc-addressing,
    #   kind=ast,
    #   comment=One wake of an owner resolved via unified _resolve (index_only=True): ResolveStatus.UNKNOWN inserts non-terminal sb_actions state='deferred' with immutable evidence['wake']={text, prepared}, zero engine_once intent and zero digest consumption; terminal non-live finishes failed; LIVE inserts state='intended' with immutable evidence['wake'] and PID+ticks wake_claim before digest.attach, actions.wake and Door.send.,
    # ]
    def _wake(self, owner: str, text: str, *, event, program, commitment=None, rule=None, now=None,
              session: str | None = None, again: bool = False, prepared=None) -> dict | None:
        """One wake of ``owner`` (resolved via ``_resolve``, unless ``session`` already is it), once per cause.

        Transient ``ResolveStatus.UNKNOWN`` writes a non-terminal ``sb_actions.state='deferred'`` row carrying
        immutable ``evidence["wake"] = {"text": text, "prepared": prepared}`` with zero ``engine_once`` intent and
        zero digest consumption; ``_deferred_wakes`` recovers and dispatches it on a later pass.
        """
        at = time.time() if now is None else now
        wake_payload = {"text": text, "prepared": prepared}
        if session is None:
            res = self._resolve(owner)
            if res.status == ResolveStatus.UNKNOWN:
                return actions.defer(
                    self.store, "wake", event=event, commitment=commitment, rule=rule, program=program,
                    target=owner,
                    evidence={"wake": wake_payload, "deferred_why": res.reason, "deferred_since": at},
                    now=at,
                )
            if res.status != ResolveStatus.LIVE or not res.session:
                row = actions.intend(self.store, "wake", event=event, commitment=commitment, rule=rule,
                                     program=program, target=owner, now=at)
                if row is None and again:
                    row = actions.reopen(self.store, "wake", event=event, commitment=commitment, rule=rule, now=at)
                if row is None:
                    return None
                return actions.finish(
                    self.store, row, "failed",
                    evidence={"status": res.status.value, "why": res.reason or f"{owner} resolves to nobody"},
                    now=at,
                )
            session = res.session
        claim = return_actions._witness(os.getpid()) or {"pid": os.getpid(), "start": -1}
        ev = {"wake": wake_payload, "wake_claim": claim}
        row = actions.intend(self.store, "wake", event=event, commitment=commitment, rule=rule, program=program,
                             target=owner, state="intended", evidence=ev, now=at)
        if row is None and again:
            row = actions.reopen(self.store, "wake", event=event, commitment=commitment, rule=rule, now=at)
            if row is not None:
                with self.store.write("sb") as tx:
                    tx.execute("UPDATE sb_actions SET evidence=? WHERE id=? AND state='intended'",
                               (json.dumps(ev, sort_keys=True), row["id"]))
                row = {**row, "evidence": ev}
        if row is None:
            return None
        if prepared is None:
            send_text, taken = self.digest.attach(session, text, program=program)
        else:
            send_text, taken = prepared["message"], partial(self.digest.take, prepared["digest_ids"])
        got = actions.wake(self.store, self.seats.door, row, session, send_text, label=LABEL, now=at)
        taken((got.get("receipt") or {}).get("state"), row["key"])
        return got

    # @beacon[
    #   id=engine-sb@deferred_wakes,
    #   slice_labels=opc-engine,opc-addressing,
    #   kind=ast,
    #   comment=Quiet-system retry and crash recovery for sb_actions wake rows in state IN ('deferred','intended') carrying immutable evidence['wake'] with zero engine_once row: yields to live PID+ticks wake_claim across I/O, recovers dead claimants via atomic SQLite CAS preserving evidence['wake'], keeps any engine_once-present uncertain send strictly query-only, and dispatches once via Door.,
    # ]
    def _deferred_wakes(self, now: float) -> list[str]:
        """Drain deferred and pre-Door crashed wakes on ``Switchboard.step`` with crash-safe ``wake_claim`` CAS."""
        said: list[str] = []
        alive_fn = self.world.get("alive")
        raw_rows = self.store.read(
            "SELECT * FROM sb_actions WHERE kind='wake' AND would=0 AND state IN ('deferred', 'intended') ORDER BY id"
        )
        for raw in raw_rows:
            raw_ev = raw["evidence"]
            evidence = json.loads(raw_ev) if raw_ev else None
            if not isinstance(evidence, dict) or "wake" not in evidence:
                continue
            with self.store.once(raw["key"]) as act:
                if act.intent is not None or act.outcome is not None:
                    continue   # Door.send already committed engine_once: strictly query-only, NEVER replay
            if raw["state"] == "intended":
                claim = evidence.get("wake_claim")
                if claim is not None and return_actions.claimant_alive(claim, alive=alive_fn) is not False:
                    continue   # live overlapping drain owns it across I/O
            res = self._resolve(raw["target"])
            if res.status == ResolveStatus.UNKNOWN:
                if raw["state"] == "deferred":
                    continue   # no-op: zero DB write churn while still unknown
                new_ev = {k: v for k, v in evidence.items() if k != "wake_claim"}
                new_ev["deferred_why"] = res.reason
                new_ev.setdefault("deferred_since", now)
                with self.store.write("sb") as tx:
                    tx.execute(
                        "UPDATE sb_actions SET state='deferred', evidence=? "
                        "WHERE id=? AND state=? AND COALESCE(evidence,'')=?",
                        (json.dumps(new_ev, sort_keys=True), raw["id"], raw["state"], raw_ev or ""),
                    )
                continue
            if res.status != ResolveStatus.LIVE or not res.session:
                fin_ev = {"status": res.status.value, "why": res.reason or f"{raw['target']} resolves to nobody"}
                with self.store.write("sb") as tx:
                    changed = tx.execute(
                        "UPDATE sb_actions SET state='failed', done_at=?, receipt=NULL, evidence=? "
                        "WHERE id=? AND state=? AND COALESCE(evidence,'')=?",
                        (now, json.dumps(fin_ev), raw["id"], raw["state"], raw_ev or ""),
                    ).rowcount
                    if changed:
                        tx.event("action.done", at=now, program=raw["program"], session=raw["target"],
                                 subject=raw["key"], action=raw["kind"], state="failed", would=False,
                                 commitment=raw["commitment"], rule=raw["rule"], receipt=None, evidence=fin_ev)
                if changed:
                    said.append(f"{raw['key']}: deferred wake failed ({res.status.value}: {fin_ev['why']})")
                continue
            mine = return_actions._witness(os.getpid()) or {"pid": os.getpid(), "start": -1}
            claimed_row = None
            with self.store.write("sb") as tx:
                cur = tx.execute("SELECT * FROM sb_actions WHERE id=?", (raw["id"],)).fetchone()
                if cur is None or cur["state"] != raw["state"] or (cur["evidence"] or "") != (raw_ev or ""):
                    continue
                cur_ev = json.loads(cur["evidence"]) if cur["evidence"] else {}
                if "wake" not in cur_ev:
                    continue
                new_ev = {**cur_ev, "wake_claim": mine}   # preserves cur_ev["wake"] unchanged
                changed = tx.execute(
                    "UPDATE sb_actions SET state='intended', intended_at=?, evidence=? "
                    "WHERE id=? AND state=? AND COALESCE(evidence,'')=?",
                    (now, json.dumps(new_ev, sort_keys=True), raw["id"], raw["state"], raw_ev or ""),
                ).rowcount
                if changed != 1:
                    continue
                claimed_row = actions._view(tx.execute("SELECT * FROM sb_actions WHERE id=?", (raw["id"],)).fetchone())
            if claimed_row is None:
                continue
            with self.store.once(claimed_row["key"]) as act:
                if act.intent is not None or act.outcome is not None:
                    continue
            wake_data = (claimed_row.get("evidence") or {}).get("wake") or {}
            text = wake_data.get("text") or ""
            prepared = wake_data.get("prepared")
            if prepared is None:
                send_text, taken = self.digest.attach(res.session, text, program=claimed_row.get("program"))
            else:
                send_text, taken = prepared["message"], partial(self.digest.take, prepared["digest_ids"])
            got = actions.wake(self.store, self.seats.door, claimed_row, res.session, send_text, label=LABEL, now=now)
            taken((got.get("receipt") or {}).get("state"), claimed_row["key"])
            said.append(f"{claimed_row['key']}: deferred wake → {got['state']} ({res.session})")
        return said

    # @beacon[
    #   id=engine-sb@switchboard_resolve,
    #   slice_labels=opc-engine,opc-addressing,opc-data-questions,
    #   kind=ast,
    #   comment=Thin delegate to unified engine.seats.address.resolve(..., meta=self.meta, index_only=True) (strict SQLite index only, zero hot-loop I/O; no duplicate resolver ladder or unreadable-session pass-through).,
    # ]
    def _resolve(self, owner: str | None) -> Resolved:
        """Resolve an owner address through ``Seats.resolve`` (strict ``index_only=True`` on the keeper hot loop)."""
        text = str(owner or "").strip()
        if not text:
            return Resolved("", "program", status=ResolveStatus.UNRESOLVED, reason="empty owner")
        seats = self.seats
        if seats is None:
            from ..seats import Seats
            seats = Seats(self.store)
        try:
            return seats.resolve(text, meta=self.meta, index_only=True)
        except Exception as err:  # noqa: BLE001 — unreadable resolution stays UNKNOWN, never raw pass-through
            return Resolved(text, "program", status=ResolveStatus.UNKNOWN,
                            reason=f"resolve failed ({type(err).__name__}: {err})")

    # ------------------------------------------------------------------ TIMERS · HANG · TELL

    # @beacon[
    #   id=engine-sb@timers,
    #   slice_labels=opc-engine,
    #   kind=ast,
    #   comment=TIMERS (spec VXED27 §15 step 4, §18): each rule with an every that came due journals timer.fired (only while some program is opted in and on) and runs its checks for each live Conductor of such a program: the context watchdog wakes a Conductor past its own profile's hand-off target with no hand-off begun once (text.hand_off_now), and at the second consecutive firing in the same tenure tells the Manager on duty once, classed by the delivery table. U2's return_clock rule is its own explicit case (contract YTGG90 §6.8, §6.11): its due stored items, no due item meaning no action child. Its numbers are the profile's; no model in it.,
    # ]
    def _timers(self, now: float, world: dict) -> list[str]:
        said = []
        for rule in [r for r in self.rules.rules.values() if r.every and "timer.fired" in r.when]:
            last = self._cursor(f"timer:{rule.name}")
            if last is not None and now - float(last) < rule.every:
                continue
            self._set_cursor(f"timer:{rule.name}", now, now)
            programs = [p for p in self._opted_in() if self.live(p)]
            if not programs:
                continue
            fired = self.store.event("sb", "timer.fired", at=now, subject=rule.name, rule=rule.name, programs=programs)
            for p in programs:
                try:
                    if rule.name in return_lanes.RETURN_TIMER_RULES:   # U2's clock: its own case (contract §6.8)
                        said += self.returns.clock(rule, p, fired, now, world)
                    else:
                        said += self._watchdog(rule, p, fired, now, world)
                except Exception as error:  # noqa: BLE001 — one program's failure never stops another's
                    said.append(f"{p}: {rule.name}: {type(error).__name__}: {' '.join(str(error).split())[:160]}")
        return said

    def _watchdog(self, rule, program: str, fired: int, now: float, world: dict) -> list[str]:
        conductor = self.meta.program(program).conductor or {}
        sid, number = conductor.get("session"), conductor.get("number")
        if not sid:
            return []
        fraction, target = (world.get("context") or checks.context_of)(sid)
        ctx = checks.Ctx(self.store, self.meta, now, {"id": fired, "kind": "timer.fired", "session": sid}, None,
                         program, {**world, "context": lambda s: (fraction, target)})
        failed, _ = checks.run(rule.require, ctx)
        tenure = f"{rule.name}:{_core(program)}:{number or 0}"
        streak = 0 if failed else int(self._cursor(f"streak:{tenure}") or 0) + 1
        self._set_cursor(f"streak:{tenure}", streak, now)
        if not streak:
            return []
        text = self.rules.text(rule.text, percent=round(100 * fraction), target=round(100 * target))
        if streak == 1:
            got = self._wake(f"conductor:{program}", text, event=None, rule=tenure, program=program, now=now)
            return [f"{program}: {rule.name} woke its Conductor {sid} ({round(100 * fraction)}%)"] if got else []
        if streak == 2 and rule.escalate == "manager":
            row = actions.intend(self.store, "wake", event=None, rule=f"{tenure}:manager", program=program,
                                 target="manager", now=now)
            if row is None:
                return []
            told = (f"{text} — told to the Manager on duty: {sid}, the Conductor of {program}, was told five minutes "
                    f"ago and has begun no hand-off")
            got = self._alert(row, told, kind="seat.stalled", program=program, reply=f"program:{program}", now=now,
                              world=world)
            return [f"{program}: {rule.name} told the Manager on duty (the second firing for {sid}; "
                    f"{got.get('delivery')})"]
        return []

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

    def _set_switch(self, program, *, off: int, by: str, why: str, now: float | None,
                    opted_in: int | None = None) -> dict:
        ensure(self.store)
        scope = _core(program) or "*"
        with self.store.write("sb") as tx:
            tx.execute("INSERT INTO sb_switch(scope, off, opted_in, by, at, why) VALUES (?,?,?,?,?,?) "
                       "ON CONFLICT(scope) DO UPDATE SET off=excluded.off, opted_in=COALESCE(?, sb_switch.opted_in), "
                       "by=excluded.by, at=excluded.at, why=excluded.why",
                       (scope, off, opted_in or 0, by, time.time() if now is None else now, why, opted_in))
        return self.switch(program)

    def _opted_in(self) -> list[str]:
        return [f"[ap:{r['scope']}]" for r in self.store.read("SELECT scope FROM sb_switch WHERE opted_in=1 AND "
                                                              "scope <> '*' ORDER BY scope")]

    def _cursor(self, name: str):
        rows = self.store.read("SELECT value FROM sb_cursor WHERE name=?", (name,))
        return rows[0]["value"] if rows else None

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
        """Work that waits on a program's Conductor: a live commitment, or a live watch other than the Manager on duty's
        own watch on that Conductor (unit 1's, registered at every start: the Conductor's own stop is that watch's to
        ring, and a program whose Conductor finished owes nobody a successor)."""
        c = _core(program)
        return bool(commitments.live(self.store, program)) or any(
            c and _core(w.get("program")) == c and not watches.on_duty(w) for w in watches.live(self.store))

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


# @beacon[
#   id=engine-sb@owned_watch_counts,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=The one batch reader of open stage-2 watches for Meta and every runtime, with the existing switch, delivery and armed-commitment filters. Resolve each indexed readable program's current Conductor once, never initiating a whole-program cold read. An unindexed or unreadable program keeps only its own indexed Conductor sessions waiting; an old Conductor may temporarily stay waiting too until the program is readable. No writes or extra control path; an unavailable store still supplies no counts.,
# ]
def owned_watch_counts(*, store: Store | None = None, meta=None, session: str | None = None) -> dict[str, int]:
    """Open stage-2 watches per session (VXED27 section 18; P3 E2.1), read once for a batch.

    ``session`` narrows the answer to one session. Indexed readable programs retain exact current-Conductor
    attribution. Never ask Meta.program for an unindexed program: that would load sources and can re-enter this
    owner through a cold row builder. On a missing index or failed program read, indexed members whose
    ``conductor == id`` retain that program's watches:
    this includes a successor, even when the watch was opened by its predecessor. No other program is affected.
    ``store`` and ``meta`` inject the readers; without a store, use the live file if present. Never writes or raises.
    """
    try:
        own = store is None
        if own:
            from ..store import default_path
            if not default_path().exists():
                return {}
            store = Store.reader()
        try:
            mine = "owner=?" if session else "owner LIKE 'session:%'"
            rows = store.read("SELECT id, owner, program, rule FROM sb_watches WHERE state IN ('open','rang') AND "
                              f"mode='deliver' AND ({mine} OR owner LIKE 'conductor:%')",
                              (f"session:{session}",) if session else ())
            if not rows:
                return {}
            switch = {r["scope"]: (r["off"], r["opted_in"]) for r in store.read("SELECT * FROM sb_switch")}
            armed = {r["watch"] for r in store.read("SELECT watch FROM sb_commitments WHERE state='armed'")}
            conductors: dict = {}
            counts: dict[str, int] = {}
            for r in rows:
                core = _core(r["program"])
                off, opted = switch.get(core or "", (0, 0))
                if not opted or off or (switch.get("*") or (0, 0))[0]:
                    continue
                if r["rule"] not in (None, "doorbell", return_lanes.RETURN_WATCH_RULE) and r["id"] not in armed:
                    continue   # a custom-rule row only while an armed commitment references it; U2's open return
                               # watches count as owned work themselves (contract YTGG90 §6.11)
                if r["owner"].startswith("conductor:"):
                    if core not in conductors:
                        from ..meta import index
                        try:
                            if index.program(store, f"[ap:{core}]") is not None:
                                if meta is None:
                                    from ..meta import Meta
                                    meta = Meta(store)
                                current = (meta.program(f"[ap:{core}]").conductor or {}).get("session")
                                conductors[core] = (current,) if current else ()
                        except Exception:  # noqa: BLE001 — only this program's attribution is unread
                            pass
                        if core not in conductors:   # unindexed and unreadable share the existing local fallback
                            try:
                                conductors[core] = tuple(row["id"] for row in index.sessions(
                                    store, program=f"[ap:{core}]") if row.get("conductor") == row["id"])
                            except Exception:  # noqa: BLE001 — no indexed owner; the other programs still count
                                conductors[core] = ()
                    owners = conductors[core]
                else:
                    owners = (r["owner"][len("session:"):],)
                for owner in owners:
                    if owner and (session is None or owner == session):
                        counts[owner] = counts.get(owner, 0) + 1
            return counts
        finally:
            if own:
                store.close()
    except Exception:  # noqa: BLE001 — the watch store itself is unavailable
        return {}


# @beacon[
#   id=engine-sb@owned_watches,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=The Switchboard's batch watch-count reader narrowed to one session, for the Claude, OpenCode and Antigravity lifecycle adapters. All filtering and per-program unreadable attribution belong to owned_watch_counts.,
# ]
def owned_watches(session: str | None, *, store: Store | None = None, meta=None) -> int:
    """``owned_watch_counts`` narrowed to one session; zero for an absent session or unavailable watch store."""
    return owned_watch_counts(store=store, meta=meta, session=session).get(session, 0) if session else 0


def _why(action: dict | None) -> str:
    receipt = (action or {}).get("receipt") or {}
    return " ".join(str(receipt.get("detail") or "").split())[:160] or "no detail"


def _alert(text: str, **kw) -> dict:
    """The world's alert to the Manager on duty: the inbox's ingress for a structured message (oc_inbox_agent.alert)."""
    import oc_inbox_agent
    return oc_inbox_agent.alert(text, **kw)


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
