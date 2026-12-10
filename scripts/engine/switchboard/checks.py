"""The Switchboard's checks (spec [ap:VXED27] §13): the closed list a rule may require, in code.

Each is a pure function of one ``Ctx`` (Meta's answers, the store, the event that matched, the commitment it serves)
and returns ``Check(ok, found)``. **Doubt fails**: a check that cannot read what it needs fails (the Conductor is then
woken, naming it), never passes; but a read that could not reach Workflowy under the keeper's deadline decides nothing
at all (``WorkflowyUnreachable``: the event is matched again next pass). ``run(names, ctx)`` runs them in order and
stops at the first failure.

What it hides: each check's source (Meta's ``program``/``socket``, the journal, the socket's note, the launcher's
refusals), read through ``ctx.world`` where a test replaces it.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import time

from ..meta.rules import backend_of
from ..meta.views import is_silent, source_silent

CAP_PER_HOUR = 14   # P12 (§30.4): automatic starts per program per hour, a runaway guard set one above the busiest real
                    # hour: in the usage ledger's 14 days to 2026-12-01 the busiest hour of Conductor-started workers was
                    # 13 ([ap:RT86BM], 2026-11-28 13:57-14:57 UTC; six programs passed the default 6), helper [ap:MRQTGS]
SUSPENDING = ("manager", "dan", "relay", "unknown")   # §23.1: a Manager's word (the inbox's relay of the primary's
                                                      # line included) or doubt suspends; notice, ask, resume, peer never


@dataclass(frozen=True)
class Check:
    ok: bool
    found: str = ""


@dataclass
class Ctx:
    store: object
    meta: object
    now: float
    event: dict | None = None
    commitment: dict | None = None
    program: str | None = None
    world: dict = field(default_factory=dict)


def _note(ctx: Ctx, handle: str) -> str:
    """One socket's note, through the world's reader (tests) or the Workflowy client (a read; the keeper's deadline
    bounds it). It once imported ``oc_inbox_agent._read_note``, which S0 deleted, so every note check failed as doubt
    ([ap:5URDDL] finding 1)."""
    read = ctx.world.get("note")
    if read is not None:
        return read(handle)
    import asyncio
    from oc_common import Workflowy

    async def go():
        async with Workflowy(lightweight=True) as wf:
            return (await wf.read_note(handle))[1]
    return asyncio.run(go())


# @beacon[
#   id=engine-sb@context_of,
#   slice_labels=opc-host-callers,
#   kind=ast,
#   comment=Read the context watchdog's measured fraction and handoff target from the one stored card/1.context for BOTH Claude and Neon (zero host call, zero legacy side-copy), OpenCode from its session/messages reading. Missing evidence is unread, never a passing check.,
# ]
def context_of(session: str, *, card: dict | None = None) -> tuple[float | None, float]:
    """(the window fraction in use, the role's hand-off target) for one session, the measure context_status uses
    (``oc_ask.context_reading``): Claude and Neon from Meta's stored card/1.context with no host call, OpenCode from
    its newest assistant message's tokens and its model. A fraction of None is unread."""
    from oc_ask import RECENT, context_reading
    if str(session).startswith(("agy-", "cc-")):
        card = stored_card(session) if card is None else card
        report = card.get("context") if isinstance(card, dict) else None
        role = ((card.get("identity") or {}).get("role")
                if isinstance(card, dict) and isinstance(card.get("identity"), dict) else None)
        labels = card.get("labels") if isinstance(card, dict) and isinstance(card.get("labels"), dict) else {}
        sess = {"execution_id": session, **({"role": role} if role else {}), **labels}
        reading = context_reading(report=report, session=sess) if isinstance(report, dict) else None
    else:
        from oc_client import oc_get, oc_recent_messages
        meta = oc_get(f"/api/session/{session}", timeout=20) or {}
        reading = context_reading(messages=list(reversed(oc_recent_messages(session, n=RECENT))),
                                  model=meta.get("model") if isinstance(meta.get("model"), dict) else {}, session=meta)
    if not reading or not reading.get("window"):
        return None, 1.0
    return reading["used"] / reading["window"], float(reading["handoff"])


def stored_card(session: str, *, store=None) -> dict:
    """The card already indexed by Meta (``facts.card1``) and nothing else. Never perform a fresh host observation."""
    from ..meta import index
    from ..store import Store
    owned = store is None
    try:
        store = Store.reader() if owned else store
        row = index.session(store, session)
        facts = (row or {}).get("facts") or {}
        return dict(facts.get("card1") or {})
    finally:
        if owned and store is not None:
            store.close()


def ended_normally(ctx: Ctx) -> Check:
    phase = (ctx.event or {}).get("phase")
    return Check(phase == "done", f"its turn ended {phase or 'unread'}")


def report_landed(ctx: Ctx) -> Check:
    socket = (ctx.commitment or {}).get("author_socket")
    if not socket:
        return Check(False, "the commitment names no author socket")
    status = ctx.meta.socket(socket).status
    return Check(status in ("done", "continues"), f"{socket} reads {status}")


def report_says_clear(ctx: Ctx) -> Check:
    socket = (ctx.commitment or {}).get("author_socket")
    lines = [line.strip() for line in _note(ctx, socket).splitlines() if line.strip()]
    last = lines[-1] if lines else ""
    return Check(last.lower().startswith("launch: clear"), f"its last line is {last[:80]!r}" if last else "no last line")


def target_prompt_present(ctx: Ctx) -> Check:
    c = ctx.commitment or {}
    note = _note(ctx, f"[ap:{c.get('socket')}]")
    from oc_seat import title_role
    role = title_role("", note)
    fingerprint = hashlib.sha256(note.encode("utf-8")).hexdigest()
    if not role:
        return Check(False, f"[ap:{c.get('socket')}] holds no prompt (no session_role: or dispatch: block)")
    if c.get("fingerprint") and fingerprint == c["fingerprint"]:
        return Check(False, f"[ap:{c.get('socket')}] is unchanged since the commitment")
    return Check(True, f"a {role} prompt")


def socket_never_started(ctx: Ctx) -> Check:
    socket = f"[ap:{(ctx.commitment or {}).get('socket')}]"
    sessions = ctx.meta.socket(socket).sessions
    return Check(not sessions, f"{len(sessions)} session(s) already on {socket}: {sessions[0].id}" if sessions else
                 f"nobody has started on {socket}")


def no_manager_steer_since(ctx: Ctx) -> Check:
    """No Manager's word reached the program since the commitment was last armed (made, confirmed or resumed: what the
    Conductor confirmed it has read)."""
    c = ctx.commitment or {}
    since = c.get("changed_at") if c.get("state") == "armed" and c.get("changed_at") else c.get("made_at")
    steers = [e for e in ctx.store.events(kinds=["steer.arrived"], program=c.get("program"), since=since)
              if e.get("cause") in SUSPENDING]
    if steers:
        e = steers[-1]
        return Check(False, f"{e.get('cause')} input {e.get('input') or '?'} reached {e.get('session')} at "
                            f"{time.strftime('%H:%M', time.gmtime(e['at']))} UTC")
    return Check(True, "no Manager's word since the commitment")


def admission(ctx: Ctx) -> Check:
    read = ctx.world.get("admission")
    if read is None:   # the allocator's and the launcher's own readers (admission.read)
        from .admission import read
    ok, found = read(ctx.commitment)
    return Check(bool(ok), found)


def within_cap(ctx: Ctx) -> Check:
    program = (ctx.commitment or {}).get("program") or ctx.program
    rows = ctx.store.read("SELECT COUNT(*) AS n FROM sb_actions WHERE kind='start_seat' AND would=0 AND program=? "
                          "AND intended_at > ?", (program, ctx.now - 3600))
    n = int(rows[0]["n"]) if rows else 0
    return Check(n < CAP_PER_HOUR, f"{n} automatic start(s) in the last hour (cap {CAP_PER_HOUR})")


# @beacon[
#   id=engine-sb@no_live_conductor,
#   slice_labels=opc-engine,opc-host-callers,
#   kind=ast,
#   comment=Recheck a program with no cached Conductor through a fresh Meta program view before declaring nobody live; cold discovery can select all backends and hydrate missing linked records. Scope deciding silence to Workflowy and the newest bound tenure's backend, retaining unknown liveness. An unrelated Antigravity outage does not hold Claude decisions; not-offered evidence still cannot prove an Antigravity tenure gone. Optional open-work evidence must also permit the alert.,
# ]
def no_live_conductor(ctx: Ctx) -> Check:
    program = ctx.program
    if not program:
        return Check(False, "the event names no program")
    if ctx.meta.program(program).conductor:
        return Check(False, "its Conductor is live")
    fresh = ctx.meta.program(program, fresh=True)
    if fresh.conductor:
        return Check(False, f"its Conductor {fresh.conductor.get('session')} is live (read now)")
    cov = fresh.coverage or {}
    tenures = getattr(fresh, "tenures", None) or ()
    bound = [t for t in tenures if isinstance(t, dict) and t.get("session")]
    top = max(bound, key=lambda t: int(t.get("number") or 0)) if bound else None
    top_backend = backend_of(top["session"]) if top else None
    if top is not None:
        needed = ("workflowy", top_backend)
        silent = [k for k in needed if source_silent(cov, k, backend=top_backend)]
    else:
        silent = [k for k, v in cov.items() if k != "antigravity" and is_silent(v)]
    if silent:
        return Check(False, f"its sources are silent ({', '.join(silent)}): nothing is decided")
    if top is not None and "live" in top and top["live"] is None:
        return Check(False, f"its Conductor tenure -{int(top.get('number') or 0):03d} ({top['session']}) is UNKNOWN: "
                            "nothing is decided")
    open_work = ctx.world.get("open_work")
    if open_work is not None and not open_work(program):
        return Check(False, "no open watch or live commitment")
    return Check(True, "no live Conductor")


def context_past_target(ctx: Ctx) -> Check:
    session = (ctx.event or {}).get("session")
    if "context" not in ctx.world and str(session).startswith(("agy-", "cc-")):
        # P3b §6.6.3: the same stored card/1.context for both host runtimes, reusing this check's Store (no extra reader).
        fraction, target = context_of(session, card=stored_card(session, store=ctx.store))
    else:
        fraction, target = (ctx.world.get("context") or context_of)(session)
    return Check(fraction is not None and fraction >= target, f"at {fraction} of its window (hand-off {target})")


def no_handoff_begun(ctx: Ctx) -> Check:
    p = ctx.meta.program(ctx.program)
    current = (p.conductor or {}).get("number") or 0
    newer = [t for t in p.tenures if int(t.get("number") or 0) > int(current)]
    return Check(not newer, f"a newer tenure -{int(newer[0]['number']):03d} is reserved" if newer else "no hand-off begun")


CHECKS = {f.__name__: f for f in (ended_normally, report_landed, report_says_clear, target_prompt_present,
                                  socket_never_started, no_manager_steer_since, admission, within_cap,
                                  no_live_conductor, context_past_target, no_handoff_begun)}


def run(names, ctx: Ctx) -> tuple[str | None, Check]:
    """The checks in order, stopping at the first that fails → (the failing check's name or None, its Check). A
    check whose read could not reach Workflowy under the keeper's deadline decides nothing, neither pass nor fail: it
    raises WorkflowyUnreachable, and its event is matched again next pass."""
    from workflowy_invocation import WorkflowyUnreachable, missed_since, pass_mark
    last = Check(True, "")
    for name in names:
        mark = pass_mark()
        try:
            last = CHECKS[name](ctx)
        except WorkflowyUnreachable:
            raise
        except Exception as error:  # noqa: BLE001 — doubt fails, never passes (D63)
            last = Check(False, f"could not be read ({type(error).__name__}: {' '.join(str(error).split())[:160]})")
        if missed_since(mark):   # a read below it met the pass's deadline, even one a reader turned into "silent"
            raise WorkflowyUnreachable(f"the check {name} could not reach Workflowy: decided next pass", what=name)
        if not last.ok:
            return name, last
    return None, last
