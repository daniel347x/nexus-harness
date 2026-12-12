"""The Switchboard's commitments (spec [ap:VXED27] §10, §11, P8–P10, P12): a model's instruction, given in advance,
that switches a rule on for one hand-off. One live commitment per target socket (P9's data, a partial unique index);
no expiry (P12's hour removed, D0 §22.2): a commitment closes when its watch closes unfired, when its program is sealed,
or when it is cancelled.

What a caller learns: ``make`` · ``confirm`` · ``cancel`` · ``resume`` · ``change`` (the life, each journalled as
``commitment.changed``), ``get``, ``live``, ``armed_on(store, socket)`` (the read ``oc_seat.guard_socket`` makes) and
``label(id)`` (``C-0041``). States: armed · held · suspended (live) · fired · cancelled · closed · failed.
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import time

import session_ids
from ..store import Store

SCHEMA_NAME = "sb.commitments"
SCHEMA = (
    ("CREATE TABLE sb_commitments(id INTEGER PRIMARY KEY AUTOINCREMENT, program TEXT NOT NULL, rule TEXT NOT NULL, "
     "watch INTEGER, socket TEXT NOT NULL, agent TEXT, command TEXT, made_by TEXT, made_at REAL NOT NULL, "
     "fingerprint TEXT, state TEXT NOT NULL, reason TEXT, changed_at REAL, ruling TEXT, body TEXT NOT NULL)",
     "CREATE UNIQUE INDEX sb_commitments_live ON sb_commitments(socket) WHERE state IN ('armed','held','suspended')",
     "CREATE INDEX sb_commitments_program ON sb_commitments(program, state)"),
    # 2 · W6-Engine-Typed P6: typed seat/helper/model-pin commitment columns
    ("ALTER TABLE sb_commitments ADD COLUMN seat_kind TEXT NULL",
     "ALTER TABLE sb_commitments ADD COLUMN parent_seat TEXT NULL",
     "ALTER TABLE sb_commitments ADD COLUMN model_pinned INTEGER NOT NULL DEFAULT 0 "
     "CHECK(model_pinned IN (0, 1))",
     "ALTER TABLE sb_commitments ADD COLUMN pinned_model TEXT NULL"),
)
LIVE = ("armed", "held", "suspended")
ENDED = ("fired", "cancelled", "closed", "failed")
STATES = LIVE + ENDED
ENV = "OC_SB_COMMITMENT"   # set on the commitment's own start (actions.start_seat): oc_seat's guard lets it through
_ID = re.compile(r"^(?:C-)?0*(\d+)$", re.I)
_KINDS: frozenset[str] | None = None


def _valid_seat_kinds() -> frozenset[str]:
    """The closed seat kinds ``config/session_kinds.toml`` declares, read once and cached."""
    global _KINDS
    if _KINDS is None:
        import tomllib
        path = Path(__file__).resolve().parents[3] / "config" / "session_kinds.toml"
        with path.open("rb") as stream:
            data = tomllib.load(stream)
        _KINDS = frozenset((data.get("kinds") or {}).keys())
    return _KINDS


class CommitmentError(ValueError):
    """A commitment verb refused: nothing changed."""


def ensure(store: Store) -> None:
    store.schema(SCHEMA_NAME, SCHEMA)


def label(cid) -> str:
    return f"C-{int(cid):04d}"


def parse_id(value) -> int:
    m = _ID.match(str(value or "").strip())
    if not m:
        raise CommitmentError(f"{value!r} is not a commitment (C-0041, or 41)")
    return int(m.group(1))


def core(handle) -> str | None:
    m = re.search(r"\[?ap:([A-Za-z0-9]+)\]?", str(handle or ""))
    return m.group(1).upper() if m else None


def _view(row) -> dict:
    body = json.loads(row["body"]) if row["body"] else {}
    return {**body, **{k: row[k] for k in row.keys() if k != "body"},
            "command": json.loads(row["command"]) if row["command"] else None, "label": label(row["id"])}


def get(store: Store, cid) -> dict | None:
    ensure(store)
    rows = store.read("SELECT * FROM sb_commitments WHERE id=?", (parse_id(cid),))
    return _view(rows[0]) if rows else None


def live(store: Store, program: str | None = None) -> list[dict]:
    """The live commitments (armed, held, suspended), oldest first; one program's when given."""
    ensure(store)
    rows = store.read("SELECT * FROM sb_commitments WHERE state IN ('armed','held','suspended') ORDER BY id")
    c = core(program)
    return [_view(r) for r in rows if not c or core(r["program"]) == c]


# @beacon[
#   id=engine-sb@armed_on,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=P9's read (spec VXED27 §16): the live commitment (armed, held or suspended) that targets this socket, or None. oc_seat.guard_socket refuses every start on such a socket, --force included, unless the start is that commitment's own (OC_SB_COMMITMENT).,
# ]
def armed_on(store: Store, socket: str) -> dict | None:
    c = core(socket) or str(socket or "").strip()
    rows = store.read("SELECT * FROM sb_commitments WHERE socket=? AND state IN ('armed','held','suspended')", (c,))
    return _view(rows[0]) if rows else None


def make(store: Store, *, program: str, socket: str, watch: int | None, agent: str | None, command: list | None,
         made_by: str | None, rule: str = "author_to_worker", fingerprint: str | None = None, body: dict | None = None,
         now: float | None = None, seat_kind: str | None = None, parent_seat: str | None = None,
         model_pinned: bool | int = False, pinned_model: str | None = None) -> dict:
    """Arm one commitment (one live per target socket: a second is refused, naming the first). The typed seat facts
    (``seat_kind``, ``parent_seat``, ``model_pinned``, ``pinned_model``) land on their own columns, falling back to the
    same fields in ``body`` when the caller did not name them; an unknown seat kind or an unparseable parent is
    refused before anything is written."""
    ensure(store)
    if isinstance(body, dict):
        if seat_kind is None:
            seat_kind = body.get("seat_kind")
        if parent_seat is None:
            parent_seat = body.get("parent_seat")
        if not model_pinned:
            model_pinned = body.get("model_pinned", False)
        if pinned_model is None:
            pinned_model = body.get("pinned_model")
    if seat_kind is not None and seat_kind not in _valid_seat_kinds():
        raise CommitmentError(f"unknown seat_kind {seat_kind!r}")
    parent = None
    if parent_seat is not None:
        try:
            parent = session_ids.parse_session_id(parent_seat).canonical_id
        except (TypeError, ValueError):
            raise CommitmentError(f"{parent_seat!r} is not a parent session id") from None
    pinned_flag = 1 if model_pinned else 0
    pinned_str = str(pinned_model).strip() if pinned_model else None
    now = time.time() if now is None else now
    target = core(socket)
    if not target:
        raise CommitmentError(f"{socket!r} is not a socket handle ([ap:S])")
    held = armed_on(store, target)
    if held:
        raise CommitmentError(f"[ap:{target}] is already armed by {held['label']} ({held['state']}): cancel it first "
                              f"(oc.sh switchboard cancel {held['id']})")
    with store.write("sb") as tx:
        cid = tx.execute("INSERT INTO sb_commitments(program, rule, watch, socket, agent, command, made_by, made_at, "
                         "fingerprint, state, changed_at, body, seat_kind, parent_seat, model_pinned, pinned_model) "
                         "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                         (program, rule, watch, target, agent, json.dumps(command) if command else None, made_by, now,
                          fingerprint, "armed", now, json.dumps(body or {}, sort_keys=True),
                          seat_kind, parent, pinned_flag, pinned_str)).lastrowid
        tx.event("commitment.changed", at=now, program=program, subject=label(cid), state="armed", by=made_by,
                 socket=f"[ap:{target}]", rule=rule)
    return get(store, cid)


# @beacon[
#   id=engine-sb@change,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=One commitment's life (spec VXED27 §10, §11): moves it to a new state (armed, held, suspended, fired, cancelled, closed, failed) only from a state that allows it, with its reason, and journals commitment.changed in the same transaction; an ended commitment never moves again.,
# ]
def change(store: Store, cid, state: str, *, reason: str | None = None, by: str | None = None,
           ruling: str | None = None, allowed: tuple = LIVE, now: float | None = None) -> dict:
    if state not in STATES:
        raise CommitmentError(f"{state!r} is not a commitment state ({', '.join(STATES)})")
    now = time.time() if now is None else now
    found = get(store, cid)
    if found is None:
        raise CommitmentError(f"no commitment {cid}")
    if found["state"] not in allowed:
        raise CommitmentError(f"{found['label']} is {found['state']}: it cannot become {state}")
    with store.write("sb") as tx:
        changed = tx.execute("UPDATE sb_commitments SET state=?, reason=?, changed_at=?, ruling=COALESCE(?, ruling) "
                             "WHERE id=? AND state=?", (state, reason, now, ruling, found["id"], found["state"])).rowcount
        if not changed:
            raise CommitmentError(f"{found['label']} changed while this ran: nothing done")
        tx.event("commitment.changed", at=now, program=found["program"], subject=found["label"], state=state,
                 previous=found["state"], reason=reason, by=by, **({"ruling": ruling} if ruling else {}))
    return get(store, found["id"])


def confirm(store: Store, cid, *, by: str | None = None, now: float | None = None) -> dict:
    """A suspended commitment armed again (the pass runs its checks now if its watch already ended)."""
    return change(store, cid, "armed", reason="confirmed", by=by, allowed=("suspended",), now=now)


def cancel(store: Store, cid, *, by: str | None = None, why: str | None = None, now: float | None = None) -> dict:
    return change(store, cid, "cancelled", reason=why or "cancelled", by=by, now=now)


def resume(store: Store, cid, *, ruling: str, by: str | None = None, now: float | None = None) -> dict:
    """A held commitment armed again with its ruling recorded: every other check still runs (never P9, admission or
    socket_never_started)."""
    if not core(ruling):
        raise CommitmentError(f"a resume names its ruling: --ruling \"[ap:DECISION]\" (not {ruling!r})")
    return change(store, cid, "armed", reason="resumed by ruling", by=by, ruling=ruling, allowed=("held",), now=now)
