"""The Switchboard's actions (spec [ap:VXED27] §14, P11): ``start_seat`` · ``wake`` · ``write``, each once per cause.

Every action is intent, act, outcome: its ``sb_actions`` row is written before the act (``UNIQUE(kind, event,
commitment, rule)``: one action per cause), the act runs inside ``store.once(key)`` (key ``sb:‹kind›:‹event›:‹commitment
or rule›``) and never under the store's lock, and its outcome is recorded after it with an ``action.done`` event.
A *would-have* action (stage 1, P17: a mirrored watch, a program not opted in, the off switch) is recorded the same way,
``would: true``, and nothing is done.

After a crash: a wake is the Door's (its intent holds the exact message id, settled by the keeper's first step and
read back here by ``reconcile``); a start settles by the socket's sessions (``settle_start``): a session there is
adopted, and none is ever started a second time.
"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import time

from ..store import Store

SCHEMA_NAME = "sb.actions"
SCHEMA = (
    ("CREATE TABLE sb_actions(id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, event INTEGER, "
     "commitment INTEGER, rule TEXT, program TEXT, target TEXT, key TEXT NOT NULL, state TEXT NOT NULL, "
     "would INTEGER NOT NULL DEFAULT 0, intended_at REAL NOT NULL, done_at REAL, receipt TEXT, evidence TEXT)",
     "CREATE UNIQUE INDEX sb_actions_once ON sb_actions(kind, COALESCE(event, -1), COALESCE(commitment, -1), "
     "COALESCE(rule, ''))",
     "CREATE INDEX sb_actions_program ON sb_actions(program, intended_at)"),
)
ACTIONS = ("start_seat", "wake", "write")
START_PREFIX = "sb:start_seat:"
SEAT_SH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "oc_seat.sh")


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
           would: bool = False, now: float | None = None) -> dict | None:
    """The action's row, written before the act → the new row, or None when this cause already has one (once)."""
    if kind not in ACTIONS:
        raise ValueError(f"{kind!r} is not an action ({', '.join(ACTIONS)})")
    ensure(store)
    now = time.time() if now is None else now
    key = key_of(kind, event, commitment, rule)
    try:
        with store.write("sb") as tx:
            rid = tx.execute("INSERT INTO sb_actions(kind, event, commitment, rule, program, target, key, state, would, "
                             "intended_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                             (kind, event, commitment, rule, program, target, key, "would" if would else "intended",
                              1 if would else 0, now)).lastrowid
    except sqlite3.IntegrityError:
        return None
    return _view(store.read("SELECT * FROM sb_actions WHERE id=?", (rid,))[0])


# @beacon[
#   id=engine-sb@finish,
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
                          timeout=600)
    return done.returncode, (done.stdout or "") + (done.stderr or "")


# @beacon[
#   id=engine-sb@start_seat,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=The start action (spec VXED27 §14, P9, P14): runs the command the Conductor would have run (oc_seat.sh quick or dispatch --no-wait) with OC_SB_COMMITMENT=C-n, inside store.once(key); a session already on the socket is adopted, never a second start (P9's index plus the once key); the outcome names the session started or why not.,
# ]
def start_seat(store: Store, row: dict, commitment: dict, *, sessions_on=None, runner=None,
               now: float | None = None) -> dict:
    socket = f"[ap:{commitment['socket']}]"
    sessions_on = sessions_on or _sessions_on
    with store.once(row["key"]) as act:
        if act.outcome is not None:
            return finish(store, row, act.outcome, evidence=act.evidence, now=now)
        on = sessions_on(socket)
        if on:
            act.intend({"socket": socket, "command": commitment.get("command"), "adopted": on[0]})
            act.done("done", {"adopted": on[0]})
            return finish(store, row, "done", evidence={"adopted": on[0], "why": "a session was already there"},
                          now=now)
        act.intend({"socket": socket, "command": commitment.get("command")})
        try:
            code, out = (runner or _run_seat)(list(commitment.get("command") or []),
                                              {"OC_SB_COMMITMENT": commitment["label"]})
        except Exception as error:  # noqa: BLE001 — the outcome is unknown: the socket's sessions settle it
            return finish(store, row, "intended", evidence={"unknown": f"{type(error).__name__}: {error}"[:300]},
                          now=now)
        state = "done" if code == 0 else "failed"
        act.done(state, {"exit": code, "output": out[-600:]})
    return finish(store, row, state, evidence={"exit": code, "output": out[-600:]}, now=now)


def settle_start(store: Store, key: str, *, sessions_on=None, now: float | None = None) -> str:
    """A start's intent with no outcome (a crash between intent and outcome, or a lost reply): a session on its socket
    is adopted; with none, the start is recorded failed, never made a second time; a socket whose sessions cannot be
    listed whole settles nothing (it raises, and the intent waits). The Switchboard finishes the high-level hand-off
    or the failure from this outcome (Switchboard._start_outcome: its Conductor is told by the failure)."""
    sessions_on = sessions_on or (lambda socket: _sessions_on(socket, proof=True))
    with store.once(key) as act:
        if act.outcome is not None or act.intent is None:
            return f"{key}: {act.outcome or 'nothing intended'}"
        socket = act.intent.get("socket")
        on = sessions_on(socket)
        outcome, evidence = (("done", {"adopted": on[0]}) if on else
                             ("failed", {"why": f"no session on {socket} after the crash: never started again"}))
        act.done(outcome, evidence)
    rows = store.read("SELECT * FROM sb_actions WHERE key=?", (key,))
    if rows:
        finish(store, _view(rows[0]), outcome, evidence=evidence, now=now)
    return f"{key}: {outcome} ({evidence.get('adopted') or evidence.get('why')})"


def reconcile(store: Store, now: float | None = None) -> list[str]:
    """Rows still ``intended`` whose once key has an outcome (a wake the Door settled by its message id after a
    crash) are finished from that outcome."""
    ensure(store)
    said = []
    for row in store.read("SELECT * FROM sb_actions WHERE state='intended'"):
        with store.once(row["key"]) as act:
            outcome, evidence = act.outcome, act.evidence
        if outcome is not None:
            state = {"delivered": "done", "pending": "done", "done": "done", "uncertain": "failed"}.get(outcome, outcome)
            finish(store, _view(row), state, evidence=evidence, now=now)
            said.append(f"{row['key']}: settled {state}")
    return said
