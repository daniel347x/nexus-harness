"""The Switchboard's actions (spec [ap:VXED27] §14, P11): ``start_seat`` · ``wake`` · ``write``, each once per cause.

Every action is intent, act, outcome: its ``sb_actions`` row is written before the act (``UNIQUE(kind, event,
commitment, rule)``: one action per cause), the act runs inside ``store.once(key)`` (key ``sb:‹kind›:‹event›:‹commitment
or rule›``) and never under the store's lock, and its outcome is recorded after it with an ``action.done`` event.
A *would-have* action (stage 1, P17: a mirrored watch, a program not opted in, the off switch) is recorded the same way,
``would: true``, and nothing is done.

After a crash: a wake is the Door's (its intent holds the exact message id, settled by the keeper's first step and
read back here by ``reconcile``); a start settles by the socket's sessions (``settle_start``): a session there is
adopted, and none is ever started a second time.

A start made inside a keeper pass runs detached (Desk-316's third part, [ap:RKOXZ0]), the way ``return_actions``
spawns its children: its intent is durable first, then one ``oc_seat.sh`` child in its own session (capped at
``START_LIMIT`` by ``timeout``, as the inline start was) writes its output and then its exit status into
``seat-starts/`` beside the store, and its process witness goes on the action row. The pass returns at once with the
outcome unknown; a later pass settles it under the same key (``reconcile`` as soon as the child has ended, the keeper's
first step after a minute): its exit status, read exactly as the inline start's (0 done, else failed); killed at the
cap, or dead with no exit written, the socket's sessions decide as after a crash; still running, unknown. It is never
started a second time. Outside a pass (U2's start child, a test's runner) the start runs inline as before.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import time

from workflowy_invocation import current_pass_deadline

from anchor_ids import parse_handle
import session_ids
from ..store import Store

SCHEMA_NAME = "sb.actions"
SCHEMA = (
    ("CREATE TABLE sb_actions(id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, event INTEGER, "
     "commitment INTEGER, rule TEXT, program TEXT, target TEXT, key TEXT NOT NULL, state TEXT NOT NULL, "
     "would INTEGER NOT NULL DEFAULT 0, intended_at REAL NOT NULL, done_at REAL, receipt TEXT, evidence TEXT)",
     "CREATE UNIQUE INDEX sb_actions_once ON sb_actions(kind, COALESCE(event, -1), COALESCE(commitment, -1), "
     "COALESCE(rule, ''))",
     "CREATE INDEX sb_actions_program ON sb_actions(program, intended_at)"),
    # 2 · W6-Engine-Typed P6: typed action/subject + fork return page registration columns
    ("ALTER TABLE sb_actions ADD COLUMN action_kind TEXT NULL",
     "ALTER TABLE sb_actions ADD COLUMN subject_ref TEXT NULL",
     "ALTER TABLE sb_actions ADD COLUMN return_page_ap TEXT NULL "
     "CHECK(return_page_ap IS NULL OR (substr(return_page_ap,1,4)='[ap:' "
     "AND substr(return_page_ap,-1,1)=']' AND length(return_page_ap)>=7))",
     "ALTER TABLE sb_actions ADD COLUMN return_page_attempt INTEGER NULL "
     "CHECK(return_page_attempt IS NULL OR return_page_attempt >= 1)",
     "ALTER TABLE sb_actions ADD COLUMN return_page_session TEXT NULL",
     "ALTER TABLE sb_actions ADD COLUMN return_page_at REAL NULL",
     "UPDATE sb_actions SET action_kind = kind, subject_ref = target WHERE action_kind IS NULL"),
)
ACTIONS = ("start_seat", "wake", "write")
START_PREFIX = "sb:start_seat:"
SEAT_SH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "oc_seat.sh")
START_LIMIT = 600         # a start's own cap, inline or detached: past it the start is killed and its outcome unknown
STARTS_DIR = "seat-starts"   # a detached start's output and exit status, beside the store (return_actions' rule)
TIMED_OUT = (124, 137)    # timeout(1)'s exits at START_LIMIT (TERM, then KILL): unknown, never read as a failure
# The detached child: the start under its cap, then its exit status written whole (renamed into place), so a reader
# sees the status or nothing. $1 is oc_seat.sh; the rest is the commitment's own command.
_DETACHED = ('seat="$1"; shift; timeout -k 10 "$OC_START_LIMIT" bash "$seat" "$@"; code=$?; '
             'printf "%s\\n" "$code" > "$OC_START_EXIT.tmp" && mv -f "$OC_START_EXIT.tmp" "$OC_START_EXIT"')


def ensure(store: Store) -> None:
    store.schema(SCHEMA_NAME, SCHEMA)


def key_of(kind: str, event, commitment=None, rule=None) -> str:
    return f"sb:{kind}:{'-' if event is None else event}:{commitment if commitment is not None else rule}"


def _view(row) -> dict:
    out = dict(row)
    for k in ("receipt", "evidence"):
        out[k] = json.loads(out[k]) if out.get(k) else None
    return out


def intend(store: Store, kind: str, *, event, commitment=None, rule=None, program=None, target=None,
           would: bool = False, state: str | None = None, evidence: dict | None = None,
           now: float | None = None) -> dict | None:
    """The action's row, written before the act → the new row, or None when this cause already has one (once).

    ``state`` defaults to ``'would'`` when ``would=True`` else ``'intended'``; ``state='deferred'`` inserts one
    non-terminal deferred row (zero ``engine_once`` intent; terminal ``action.done`` is journalled only by ``finish``).
    """
    if kind not in ACTIONS:
        raise ValueError(f"{kind!r} is not an action ({', '.join(ACTIONS)})")
    ensure(store)
    now = time.time() if now is None else now
    key = key_of(kind, event, commitment, rule)
    row_state = "would" if would else (state or "intended")
    ev_json = json.dumps(evidence, sort_keys=True) if evidence is not None else None
    try:
        with store.write("sb") as tx:
            rid = tx.execute("INSERT INTO sb_actions(kind, event, commitment, rule, program, target, key, state, would, "
                             "intended_at, evidence, action_kind, subject_ref) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                             (kind, event, commitment, rule, program, target, key, row_state,
                              1 if would else 0, now, ev_json, kind, target)).lastrowid
    except sqlite3.IntegrityError:
        return None
    return _view(store.read("SELECT * FROM sb_actions WHERE id=?", (rid,))[0])


# @beacon[
#   id=engine-sb@register_fork_page,
#   slice_labels=opc-engine,opc-fork-lane,
#   kind=ast,
#   comment=The return-triggered Conductor fork's written page, recorded on its action (contract 1AJIEE §6.4): the page is validated through H19's handle parser (an [ap:CORE] only), the optional attempt must be a positive integer and the optional session a runtime session id; a re-registration of the same page is a true no-op (zero writes, zero events), a different page is refused with zero writes (CAS on return_page_ap), and the first registration is one UPDATE guarded by return_page_ap IS NULL.,
# ]
def register_fork_page(store: Store, action_id: int, page_ap: str, *,
                       attempt: int | None = None, session: str | None = None,
                       now: float | None = None) -> dict:
    """Register the page one fork wrote for its action: validated, idempotent on the same page, and CAS-refusing a
    silent overwrite by a different page (zero writes on both the no-op and the refusal)."""
    try:
        handle = parse_handle(page_ap)
    except (TypeError, ValueError):
        handle = None
    if handle is None or handle.kind != "ap":
        raise ValueError(f"{page_ap!r} is not an AP page handle (\"[ap:PAGE]\")")
    canonical_page = handle.canonical
    if attempt is not None and (isinstance(attempt, bool) or not isinstance(attempt, int) or attempt < 1):
        raise ValueError(f"an attempt is a positive integer, not {attempt!r}")
    if session is not None:
        try:
            session = session_ids.parse_session_id(session).canonical_id
        except (TypeError, ValueError):
            raise ValueError(f"{session!r} is not a runtime session id") from None
    try:
        target_id = int(action_id)
    except (TypeError, ValueError):
        raise ValueError(f"{action_id!r} is not an action id") from None
    ensure(store)
    with store.write("sb") as tx:
        row = tx.execute("SELECT * FROM sb_actions WHERE id=?", (target_id,)).fetchone()
        if row is None:
            raise ValueError(f"no action {action_id}")
        if row["return_page_ap"] == canonical_page:
            return _view(row)
        if row["return_page_ap"] is not None:
            raise ValueError(f"action {action_id} already registered return page {row['return_page_ap']}; refusing "
                             f"overwrite with {canonical_page}")
        stamp = time.time() if now is None else float(now)
        tx.execute("UPDATE sb_actions SET return_page_ap=?, return_page_attempt=?, return_page_session=?, "
                   "return_page_at=? WHERE id=? AND return_page_ap IS NULL",
                   (canonical_page, attempt, session, stamp, target_id))
        return _view(tx.execute("SELECT * FROM sb_actions WHERE id=?", (target_id,)).fetchone())


def defer(store: Store, kind: str, *, event, commitment=None, rule=None, program=None, target=None,
          evidence: dict, now: float | None = None) -> dict | None:
    """Record one retryable non-terminal deferred action row (zero ``engine_once`` intent, never terminal ``failed``)
    → the new row, or None when this cause already has an ``sb_actions`` row."""
    return intend(store, kind, event=event, commitment=commitment, rule=rule, program=program, target=target,
                  would=False, state="deferred", evidence=evidence, now=now)


# @beacon[
#   id=engine-sb@actions.finish,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=An action's outcome (spec VXED27 §14): its sb_actions row moves to done, refused or failed (or stays would for a would-have record) with the receipt and evidence, and one action.done event is journalled in the same transaction: the journal is the whole story.,
# ]
def finish(store: Store, row: dict, state: str, *, receipt=None, evidence=None, now: float | None = None) -> dict:
    now = time.time() if now is None else now
    with store.write("sb") as tx:
        tx.execute("UPDATE sb_actions SET state=?, done_at=?, receipt=?, evidence=? WHERE id=?",
                   (state, now, json.dumps(receipt) if receipt is not None else None,
                    json.dumps(evidence) if evidence is not None else None, row["id"]))
        tx.event("action.done", at=now, program=row.get("program"), session=row.get("target"), subject=row["key"],
                 action=row["kind"], state=state, would=bool(row.get("would")), commitment=row.get("commitment"),
                 rule=row.get("rule"), receipt=receipt, evidence=evidence)
    return {**row, "state": state, "done_at": now, "receipt": receipt, "evidence": evidence}


def reopen(store: Store, kind: str, *, event, commitment=None, rule=None, now: float | None = None) -> dict | None:
    """This cause's action again, only when its last attempt was refused (nothing was sent, and the Door freed its
    key), so a held landing is tried again under the same key and the same cause → the row, intended again; None for
    any other state (done, failed, intended, would: never a second act)."""
    ensure(store)
    key = key_of(kind, event, commitment, rule)
    with store.write("sb") as tx:
        changed = tx.execute("UPDATE sb_actions SET state='intended', intended_at=?, done_at=NULL WHERE key=? AND "
                             "state='refused' AND would=0", (time.time() if now is None else now, key)).rowcount
    return _view(store.read("SELECT * FROM sb_actions WHERE key=?", (key,))[0]) if changed else None


def start_of(store: Store, commitment) -> dict | None:
    """A commitment's newest start action that was acted on (never a would-have record), or None."""
    ensure(store)
    rows = store.read("SELECT * FROM sb_actions WHERE kind='start_seat' AND commitment=? AND would=0 "
                      "ORDER BY id DESC LIMIT 1", (int(commitment),))
    return _view(rows[0]) if rows else None


def would(store: Store, kind: str, *, event, commitment=None, rule=None, program=None, target=None, why: str = "",
          now: float | None = None) -> dict | None:
    """Record what the Switchboard would have done, and do nothing (stage 1, P17)."""
    row = intend(store, kind, event=event, commitment=commitment, rule=rule, program=program, target=target,
                 would=True, now=now)
    return finish(store, row, "would", evidence={"why": why}, now=now) if row else None


# @beacon[
#   id=engine-sb@wake,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=The wake action (spec VXED27 §14): one fixed text through the Door to a session resolved now, under the action's once key (the Door records the exact message id before the send, so a crash is settled by that id, never a second message), labelled Switchboard; the receipt decides the outcome (delivered or pending: done; refused: refused, nothing sent; uncertain: failed, never replayed).,
# ]
def wake(store: Store, door, row: dict, session: str, text: str, *, label: str = "Switchboard",
         now: float | None = None) -> dict:
    try:
        receipt = door.send(session, text, key=row["key"], label=label)
    except Exception as error:  # noqa: BLE001 — nothing known to be sent: recorded failed, the pass goes on
        return finish(store, row, "failed", evidence={"error": f"{type(error).__name__}: {error}"[:300]}, now=now)
    state = {"delivered": "done", "pending": "done", "refused": "refused"}.get(receipt.state, "failed")
    return finish(store, row, state, receipt={"state": receipt.state, "message_id": receipt.message_id,
                                              "session": session, "detail": receipt.detail}, now=now)


def _sessions_on(socket: str, *, proof: bool = False) -> list[str]:
    """Every session ever on a socket, both backends (``oc_seat.socket_rows``' reading through Meta's socket).
    ``proof``: none found while a backend could not be listed whole raises, since that is no proof nothing started."""
    from ..meta import Meta
    from ..meta.views import unread
    view = Meta(Store.reader()).socket(socket)
    found = [s.id for s in view.sessions]
    if proof and not found and unread(view.coverage):
        raise LookupError(f"{socket}'s sessions could not be listed whole ({', '.join(unread(view.coverage))}): no "
                          "proof that nothing started; settled when they can be read")
    return found


def _run_seat(argv: list[str], env: dict) -> tuple[int, str]:
    done = subprocess.run(["bash", SEAT_SH, *argv], env={**os.environ, **env}, capture_output=True, text=True,
                          timeout=START_LIMIT)
    return done.returncode, (done.stdout or "") + (done.stderr or "")


def _launch(store: Store, row: dict, argv: list[str], env: dict, *, now: float | None = None) -> dict:
    """One detached start for an action whose intent is already recorded: ``oc_seat.sh`` in its own session under
    ``START_LIMIT``, its output to ``seat-starts/start-‹id›.log`` and then its exit status to ``start-‹id›.exit``
    (written whole). → its process witness (``return_actions``' own: pid and process-start ticks) with both paths."""
    from . import return_actions
    folder = (Path(store.path).parent / STARTS_DIR if store.path else   # a store in memory: a folder of its own
              Path(tempfile.mkdtemp(prefix="oc-seat-start-")))
    folder.mkdir(parents=True, exist_ok=True)
    log, status = folder / f"start-{row['id']}.log", folder / f"start-{row['id']}.exit"
    status.unlink(missing_ok=True)          # once per row: a file left by an older store's row of this id is not its
    with log.open("wb", buffering=0) as out:
        child = subprocess.Popen(["bash", "-c", _DETACHED, "oc-seat-start", SEAT_SH, *argv], stdout=out, stderr=out,
                                 stdin=subprocess.DEVNULL, start_new_session=True,
                                 env={**os.environ, **env, "OC_START_LIMIT": str(int(START_LIMIT)),
                                      "OC_START_EXIT": str(status)})
    witness = return_actions._witness(child.pid) or {"pid": child.pid, "start": None}
    return {**witness, "at": time.time() if now is None else now, "log": str(log), "exit": str(status)}


def _ended(flight: dict) -> tuple[int, str] | None:
    """A detached start's exit status and the tail of its output, once its child wrote the status; else None."""
    try:
        code = int(Path(flight["exit"]).read_text().strip())
    except (OSError, ValueError, KeyError, TypeError):
        return None
    try:
        out = Path(flight["log"]).read_bytes()[-4000:].decode("utf-8", "replace")
    except (OSError, KeyError, TypeError):
        out = ""
    return code, out


# @beacon[
#   id=engine-sb@start_seat,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=The start action (spec VXED27 §14, P9, P14): runs the command the Conductor would have run (oc_seat.sh quick or dispatch --no-wait) with OC_SB_COMMITMENT=C-n, inside store.once(key); a session already on the socket is adopted, never a second start (P9's index plus the once key). Inside a keeper pass (a PassDeadline is current, no runner injected) the start is launched detached after its intent (_launch: capped at START_LIMIT, exit status written beside the store, its process witness on the row as in_flight) and the row returns unknown at once, settled later by settle_start under the same key; elsewhere (U2's start child, a test's runner) it runs inline and the outcome names the session started or why not.,
# ]
def start_seat(store: Store, row: dict, commitment: dict, *, sessions_on=None, runner=None,
               now: float | None = None) -> dict:
    socket = f"[ap:{commitment['socket']}]"
    sessions_on = sessions_on or _sessions_on
    detached = runner is None and current_pass_deadline() is not None   # in the keeper's pass: never its wait
    key = row["key"]
    with store.once(key) as act:
        if act.outcome is not None:
            return finish(store, row, act.outcome, evidence=act.evidence, now=now)
        on = sessions_on(socket)
        if on:
            act.intend({"socket": socket, "command": commitment.get("command"), "adopted": on[0]},
                       owner_module="sb", intent_kind="start_seat", target_key=key)
            act.done("done", {"adopted": on[0]})
            return finish(store, row, "done", evidence={"adopted": on[0], "why": "a session was already there"},
                          now=now)
        act.intend({"socket": socket, "command": commitment.get("command")},
                   owner_module="sb", intent_kind="start_seat", target_key=key)
        env = {"OC_SB_COMMITMENT": commitment["label"]}
        if detached:
            try:
                flight = _launch(store, row, list(commitment.get("command") or []), env, now=now)
            except Exception as error:  # noqa: BLE001 — the outcome is unknown: the socket's sessions settle it
                return finish(store, row, "intended", evidence={"unknown": f"{type(error).__name__}: {error}"[:300]},
                              now=now)
            from . import return_actions
            noted = return_actions.annotate(store, row["id"], in_flight=flight)
            return noted or {**row, "state": "intended", "evidence": {"in_flight": flight}}
        try:
            code, out = (runner or _run_seat)(list(commitment.get("command") or []), env)
        except Exception as error:  # noqa: BLE001 — the outcome is unknown: the socket's sessions settle it
            return finish(store, row, "intended", evidence={"unknown": f"{type(error).__name__}: {error}"[:300]},
                          now=now)
        state = "done" if code == 0 else "failed"
        act.done(state, {"exit": code, "output": out[-600:]})
    return finish(store, row, state, evidence={"exit": code, "output": out[-600:]}, now=now)


# @beacon[
#   id=engine-sb@settle_start,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=A start's intent with no outcome, settled under its own key and never started again: a detached start (in_flight on its row) is read first: its exit status once written (0 done, else failed, with its output's tail, exactly as the inline start), still running is unknown (nothing recorded), killed at START_LIMIT or dead with no status written falls to the socket's sessions; otherwise (a crash, a lost reply) the socket's sessions decide: a session there is adopted, none is failed; a socket that cannot be listed whole settles nothing (it raises, the intent waits).,
# ]
def settle_start(store: Store, key: str, *, sessions_on=None, alive=None, now: float | None = None) -> str:
    """A start's intent with no outcome (a detached start, a crash between intent and outcome, or a lost reply). A
    detached start is read first: its exit status, once its child wrote it, is the outcome exactly as the inline start
    read it; a child still running leaves it unknown, recorded nowhere. Otherwise, and for a detached start killed at
    its cap or dead with no status written: a session on its socket is adopted; with none, the start is recorded
    failed, never made a second time; a socket whose sessions cannot be listed whole settles nothing (it raises, and
    the intent waits). The Switchboard finishes the high-level hand-off or the failure from this outcome
    (Switchboard._start_outcome: its Conductor is told by the failure). ``alive(witness)`` (tests) replaces the
    child's liveness read."""
    from . import return_actions
    sessions_on = sessions_on or (lambda socket: _sessions_on(socket, proof=True))
    rows = store.read("SELECT * FROM sb_actions WHERE key=?", (key,))
    flight = ((_view(rows[0]).get("evidence") or {}) if rows else {}).get("in_flight")
    with store.once(key) as act:
        if act.outcome is not None or act.intent is None:
            return f"{key}: {act.outcome or 'nothing intended'}"
        socket = act.intent.get("socket")
        ended = _ended(flight) if flight else None
        if flight and ended is None and return_actions.claimant_alive(flight, alive=alive) is not False:
            return (f"{key}: its start is still running (pid {flight.get('pid')}): unknown, never started again")
        if ended is not None and ended[0] not in TIMED_OUT:
            code, out = ended
            outcome, evidence = ("done" if code == 0 else "failed"), {"exit": code, "output": out[-600:]}
        else:
            on = sessions_on(socket)
            why = (f"its start was killed at its {START_LIMIT} s cap" if ended is not None else
                   "its start ended with no exit status" if flight else "after the crash")
            outcome, evidence = (("done", {"adopted": on[0]}) if on else
                                 ("failed", {"why": f"no session on {socket} {why}: never started again"}))
        act.done(outcome, evidence)
    if rows:
        finish(store, _view(rows[0]), outcome, evidence={**evidence, **({"in_flight": flight} if flight else {})},
               now=now)
    told = evidence.get("adopted") or evidence.get("why") or f"exit {evidence.get('exit')}"
    return f"{key}: {outcome} ({told})"


def reconcile(store: Store, now: float | None = None) -> list[str]:
    """Rows still ``intended`` whose once key has an outcome (a wake the Door settled by its message id after a
    crash) are finished from that outcome; a detached start whose child has ended is settled now (``settle_start``),
    so its hand-off follows in this same step, never a minute later: only from a status its child wrote (a file read),
    never the socket's sessions, which the keeper's first step reads for the rest after a minute."""
    ensure(store)
    said = []
    for row in store.read("SELECT * FROM sb_actions WHERE state='intended'"):
        with store.once(row["key"]) as act:
            outcome, evidence = act.outcome, act.evidence
        if outcome is not None:
            state = {"delivered": "done", "pending": "done", "done": "done", "uncertain": "failed"}.get(outcome, outcome)
            finish(store, _view(row), state, evidence=evidence, now=now)
            said.append(f"{row['key']}: settled {state}")
            continue
        flight = (_view(row).get("evidence") or {}).get("in_flight")
        ended = _ended(flight) if row["kind"] == "start_seat" and flight else None
        if ended is None or ended[0] in TIMED_OUT:   # running, killed at its cap, or dead with no status: the keeper's
            continue                                 # first step settles it after a minute, by the socket's sessions
        said.append(settle_start(store, row["key"], now=now))
    return said
