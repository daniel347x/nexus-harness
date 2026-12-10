"""Recovery (spec [ap:D0GOY0] §14.2): the keeper replaces a standing seat proved dead, on proof only, and tells the
Manager afterwards. It is the one act the keeper starts on its own, and it starts only a successor for a seat Dan
already keeps.

- **Proof only.** A held role's holder is recovered when its backend says it is gone (the host's ``gone`` or
  ``archived`` with nothing to resume, OpenCode's 404 or archive), or when its model's family is at its wall. Never on
  quietness: a holder that is merely silent is the duties' business (a wake, a reminder, then overdue on the listings).
- **An unreadable source decides nothing.** Liveness unknown (a backend that cannot be read): nothing happens; the next
  look tries again. So too a hand-over that could not reach Workflowy under the keeper's deadline before it wrote
  anything (its template page, its new page): no attempt is recorded and nobody is told.
- **At most one recovery per role per 30 minutes.** The recovery is a ``hand_over`` (the ladder's seat, a page from the
  role's template, the start, the predecessor's stand-down line) ending ``recovered``, a compare-and-swap on the tenure
  read, so a holder the Manager installed meanwhile is never retired. Then one line reaches the primary in the next
  batch. A second failure inside the 30 minutes (the successor gone again, or a start that failed) goes to the primary
  at once, and the keeper leaves the role to the Manager until the window has passed.
- **A stood-down role** (``oc.sh standing stop``) has no holder: it is left alone.

Attempts are kept in ``seats_recoveries`` (role · at · tenure · outcome · detail), so a restarted keeper keeps the limit.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import time

from workflowy_invocation import WorkflowyUnreachable

from . import tenures

WINDOW = 30 * 60
SCHEMA_NAME = "seats.recoveries"
SCHEMA = (
    ("CREATE TABLE seats_recoveries(id INTEGER PRIMARY KEY AUTOINCREMENT, role TEXT NOT NULL, at REAL NOT NULL, "
     "tenure INTEGER, outcome TEXT NOT NULL, detail TEXT)",
     "CREATE INDEX seats_recoveries_role ON seats_recoveries(role, at)"),
    # 2 · P3 E3.2: age index for bounded retention steps
    ("CREATE INDEX IF NOT EXISTS seats_recoveries_at ON seats_recoveries(at)",),
)


def ensure(store) -> None:
    store.schema(SCHEMA_NAME, SCHEMA)


def attempts(store, role: str) -> list[dict]:
    """The role's recovery record, newest first."""
    ensure(store)
    return [dict(r) for r in store.read("SELECT * FROM seats_recoveries WHERE role=? ORDER BY at DESC, id DESC",
                                        (role,))]


def _alive(session: str) -> tuple[bool | None, str, str | None]:
    from oc_standing import read_session
    seen = read_session(session, resumable=True)   # an ended Claude session a message resumes is alive
    return seen.alive, seen.reason, seen.model


class Walls:
    """The posture's wall reading by model family (oc_seat_posture), read at most once a ``keep`` seconds; an
    unreadable posture is no wall (it decides nothing)."""

    def __init__(self, keep: float = 300.0, clock=time.monotonic):
        self.keep, self.clock, self.read_at, self.bands, self.families = keep, clock, None, {}, {}

    def __call__(self, model: str | None, agent: str | None = None) -> str | None:
        import oc_seat_posture as posture
        if posture.disabled():
            return None
        if self.read_at is None or self.clock() - self.read_at > self.keep:
            self.read_at = self.clock()
            try:
                self.bands, self.families = posture.read_bands()[0] or {}, posture.call_families()
            except Exception:  # noqa: BLE001 — an unreadable posture is no evidence of a wall
                self.bands, self.families = {}, {}
        try:
            model = model or posture.model_of_agent(agent)
        except (OSError, UnicodeError):
            model = None
        family = posture.family_of(model, self.families)
        return family if family and self.bands.get(family) == "wall" else None


@dataclass(frozen=True)
class StepResult:
    """Typed outcome of one recovery pass: rendered lines, per-role outcome codes, and whether any start failed."""
    lines: list[str]
    failed: bool
    outcomes: tuple[tuple[str, str], ...] = ()


# @beacon[
#   id=engine-seats@recover,
#   slice_labels=opc-engine,opc-host-callers,
#   kind=ast,
#   comment=Observe each held-role holder through the shared liveness reader when the keeper's minute recovery clock is due, or on explicit ensure. Proved non-resumable absence or a family wall can hand over with tenure compare-and-swap, at most once per role per 30 minutes. Unknown liveness and stood-down roles stay untouched; failed starts or repeat failures tell the primary. Return typed outcomes, retaining the keeper's Workflowy deadline semantics.,
# ]
def step_result(seats, *, now: float | None = None, alive=None, wall=None, starter=None,
                dry_run: bool = False) -> StepResult:
    """One recovery look over the held roles → typed :class:`StepResult` (``lines``, ``failed``, ``outcomes``)."""
    now = time.time() if now is None else now
    alive, wall = alive or _alive, wall if wall is not None else Walls()
    ensure(seats.store)
    did: list[str] = []
    outcomes: list[tuple[str, str]] = []
    for name, decl in seats.roles.roles.items():
        if decl.how != "held":
            continue
        holder = tenures.holder(seats.store, seats.roles, name)
        if holder is None:
            continue   # stood down (the Manager's stop) or never held: left alone
        live, why, model = alive(holder.session)
        if live is None:
            outcomes.append((name, "unknown_liveness"))
            if dry_run:
                did.append(f"{name}: {holder.title} left alone: {why} (an unreadable source decides nothing)")
            continue   # an unreadable source decides nothing
        family = wall(model, holder.agent) if live else None
        if live and not family:
            outcomes.append((name, "alive"))
            if dry_run:
                did.append(f"{name}: {holder.title} left alone: {why}")
            continue
        reason = why if not live else f"its family ({family}) is at its wall"
        last = next(iter(attempts(seats.store, name)), None)
        if dry_run:
            inside = last is not None and now - last["at"] < WINDOW
            outcomes.append((name, "dry_run_told" if inside else "dry_run_recover"))
            did.append(f"{name}: {holder.title} {reason}; would " + ("tell the primary (a second failure inside 30 "
                       "minutes)" if inside else "hand it over (recovered)"))
            continue
        if last is not None and now - last["at"] < WINDOW:
            if last["outcome"] != "told" or last["tenure"] != holder.number:
                text = (f"The {name} could not be kept: {holder.title} ({holder.session}): {reason}, and the keeper "
                        f"already tried to recover it at {_hhmm(last['at'])} UTC ({last['outcome']}). It recovers a "
                        f"role at most once per 30 minutes: run `oc.sh standing hand-over {name}` (or `oc.sh standing "
                        f"stop {name}`).")
                _record(seats, name, now, holder.number, "told", {"reason": reason, "told": _now(seats, name, text,
                                                                                               holder, "twice")})
                outcomes.append((name, "told"))
                did.append(f"{name}: {holder.title} {reason}; second failure inside 30 minutes, told the primary")
            else:
                outcomes.append((name, "suppressed"))
            continue
        try:
            done = seats.hand_over(name, expect=holder.number, ending="recovered", starter=starter, now=now)
        except Exception as error:  # noqa: BLE001 — a failed start changes nothing; the Manager hears of it at once
            if isinstance(error, WorkflowyUnreachable) and not error.outcome_unknown:
                # the keeper's deadline before anything was written: no attempt, nobody told; the next look tries again
                outcomes.append((name, "waits"))
                did.append(f"{name}: {holder.title} {reason}; recovery waits: {error}")
                continue
            why_not = " ".join(str(error).split())[:300]
            text = (f"The {name} could not be recovered: {holder.title} ({holder.session}): {reason}; the "
                    f"successor's start failed ({why_not}). Nothing changed: run `oc.sh standing hand-over {name}` "
                    "when the cause is fixed.")
            _record(seats, name, now, holder.number, "failed", {"reason": reason, "error": why_not,
                                                                 "told": _now(seats, name, text, holder, "failed")})
            outcomes.append((name, "failed"))
            did.append(f"{name}: {holder.title} {reason}; the successor's start failed, told the primary")
            continue
        seat = f" on {done.agent}" + (f" ({done.pick})" if done.pick else "") if done.agent else ""
        text = f"The {name} was recovered: {holder.title} {reason}; {done.title} holds it now{seat}."
        _record(seats, name, now, holder.number, "recovered", {"reason": reason, "successor": done.title,
                                                                "told": _later(seats, text, now)})
        outcomes.append((name, "recovered"))
        did.append(f"{name}: {holder.title} {reason}; recovered: {done.title}{seat}")
    return StepResult(lines=did, failed=any(status == "failed" for _role, status in outcomes), outcomes=tuple(outcomes))


def step(seats, *, now: float | None = None, alive=None, wall=None, starter=None, dry_run: bool = False) -> list[str]:
    """One recovery look over the held roles → what it did (``dry_run``: what it would do, writing and sending
    nothing). ``alive(session) → (bool | None, why, model)`` and ``wall(model, agent) → family | None`` replace the
    backend and posture reads; ``starter`` the world of handover."""
    return step_result(seats, now=now, alive=alive, wall=wall, starter=starter, dry_run=dry_run).lines


def _record(seats, role, at, tenure, outcome, detail) -> None:
    with seats.store.write("seats") as tx:
        tx.execute("INSERT INTO seats_recoveries(role, at, tenure, outcome, detail) VALUES (?,?,?,?,?)",
                   (role, at, tenure, outcome, json.dumps(detail, ensure_ascii=False, sort_keys=True, default=str)))


def _now(seats, role, text, holder, why) -> str:
    """The primary, at once (§14.2's failure rows), through the injected Mail."""
    try:
        mail = _mail(seats)
        mail.require_live()   # W2-B WO-5: pre-cutover writes no Mail row; the attempt reports itself instead
        message = mail.send(key=f"recovery:{role}:{holder.number}:{why}", kind="notice", when="now",
                            sender="engine", recipient="role:primary", body=text, authority="system",
                            sender_actor="engine", sender_class="system", author_kind="system_notice",
                            wake_landed=False)
        return message["state"]
    except Exception as error:  # noqa: BLE001 — a failure to tell is reported, never undoes the attempt
        return f"not told: {' '.join(str(error).split())[:200]}"


def _later(seats, text, now) -> str:
    """One line to the primary in the next batch: held in the inbox's queue while it covers, else at once."""
    from . import queue
    try:
        _mail(seats).require_live()   # W2-B WO-5: pre-cutover nothing is queued and no Mail row is written
    except Exception as error:  # noqa: BLE001 — a failure to tell is reported, as it always has been
        return f"not told: {' '.join(str(error).split())[:200]}"
    if "inbox" in seats.roles.roles and seats.health("inbox", now=now).state in ("covering", "starting"):
        n = queue.admit(seats.store, "inbox", {"state": "held", "held_at": now, "sender": "Standing seats",
                                               "sender_kind": "engine", "summary": text, "text": text}, now=now)
        return f"held for the batch as 📥{n}"
    try:
        mail = _mail(seats)
        mail.require_live()
        message = mail.send(key=f"recovered:{int(now)}", kind="notice", when="now", sender="engine",
                            recipient="role:primary", body=text, authority="system",
                            sender_actor="engine", sender_class="system", author_kind="system_notice",
                            wake_landed=False)
        return message["state"]
    except Exception as error:  # noqa: BLE001 — a failure to tell is reported, never undoes the recovery
        return f"not told: {' '.join(str(error).split())[:200]}"


def _mail(seats):
    """The injected Mail every migrated Seats sender uses; never an import of the mailbox in this package."""
    mail = getattr(seats, "mail", None)
    if mail is None:
        raise RuntimeError("Seats.mail is not wired")
    return mail


def _hhmm(ts) -> str:
    return datetime.fromtimestamp(float(ts or 0), timezone.utc).strftime("%H:%M")
