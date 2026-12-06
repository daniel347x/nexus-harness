"""The digest (spec [ap:VXED27] §17, P16): what the Switchboard did meanwhile, told to a program's current Conductor
on the next message that reaches it, costing no wake and no call.

What a caller learns:

- ``add(store, program, text, *, held=False)``: one line queued for the program's Conductor (``held``: a landing kept
  while nobody was home, carried into the next Conductor's first message under ``While nobody was here:``; ``key``:
  the retried step's idempotence, contract [ap:YTGG90] §5.2 — the first write wins, and a repeat with the same key
  returns the first call's id without touching its text, ``held``, ``at`` or taken state).
- ``attach(session, message, *, program=None, stamp=None) → (message, taken)``: the one function the three places that
  compose a message to a Conductor call (the Door's injected hook, installed by the keeper; ``oc_steer.run``'s send to
  a program; ``oc_launch``'s ignitions). When ``session`` is ``program``'s current Conductor (or the caller names the
  program it resolved the session for), the program's queued lines ride inside the message, before its label's closing
  tail; ``taken(state, key)`` marks them taken under that message's key when its receipt is ``delivered`` or
  ``pending``. A refused send leaves them queued. Nothing queued: the message unchanged, and ``taken`` does nothing.
  ``stamp`` (the message's send stamp, ``oc_steer``'s): when its cause is a Manager's word (manager · dan · relay ·
  unknown, §23.1), the program's armed commitments are suspended before the send and the line saying so rides on that
  very message (queued like any line: a send that fails leaves it for the next message).
- ``Digest(store, meta)``: the same on a given store (the keeper's hook is ``Digest(...).attach``), and ``attach``'s two
  halves, the owner contract [ap:YTGG90] §6.7 names for its formatting and its taken mark, for an engine caller that
  keeps exactly what rode a message: ``prepare(session, message, *, program=None) → {"message", "digest_ids"}`` (the
  message with the lines ``attach`` would put inside it, and exactly their ids; none: the message unchanged and no
  ids) and ``take(digest_ids, state, key)`` (exactly those ids taken under the message's key, only on a ``delivered``
  or ``pending`` receipt). ``Switchboard._wake(…, prepared=)`` sends such a message without attaching again.

What it hides: ``sb_digest``, the header and the 20-line cap (the rest summed with the command that lists them), the
insertion before the label grammar's tail (``oc_steer.LABEL_TAIL``), and which program a session is the Conductor of
(Meta's ``session``/``program``, asked only when something is queued).
"""
from __future__ import annotations

import sqlite3
import time

from ..store import Store

SCHEMA_NAME = "sb.digest"
SCHEMA = (
    ("CREATE TABLE sb_digest(id INTEGER PRIMARY KEY AUTOINCREMENT, program TEXT NOT NULL, at REAL NOT NULL, "
     "text TEXT NOT NULL, held INTEGER NOT NULL DEFAULT 0, taken_key TEXT, taken_at REAL)",
     "CREATE INDEX sb_digest_open ON sb_digest(program) WHERE taken_key IS NULL"),
    ("ALTER TABLE sb_digest ADD COLUMN source_key TEXT",
     "CREATE UNIQUE INDEX sb_digest_source_key ON sb_digest(source_key) WHERE source_key IS NOT NULL"),
)
HEADER = "From the Switchboard, not Dan · since you last looked:"
HELD = "While nobody was here:"
MAX_LINES = 20
TAKEN_ON = ("delivered", "pending")


def ensure(store: Store) -> None:
    store.schema(SCHEMA_NAME, SCHEMA)


def _core(handle) -> str | None:
    import re
    m = re.search(r"\[?ap:([A-Za-z0-9]+)\]?", str(handle or ""))
    return m.group(1).upper() if m else None


# @beacon[
#   id=engine-sb@add,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=Queues one line for a program's Conductor: no key, today's plain insert; with key, the first write wins — a keyed repeat (also when a concurrent insert wins the unique non-null index on sb_digest.source_key) returns the existing row's id and never overwrites its text, held, at or taken state (contract YTGG90 §5.2). Every return-loop line passes its deterministic source key (return_lanes._line_key, u2:…) and each fork-lane delta its fork:ID:delta key; the engine's own lines stay unkeyed.,
# ]
def add(store: Store, program: str, text: str, *, held: bool = False, now: float | None = None,
        key: str | None = None) -> int:
    ensure(store)
    if key is None:
        with store.write("sb") as tx:
            return int(tx.execute("INSERT INTO sb_digest(program, at, text, held) VALUES (?,?,?,?)",
                                  (f"[ap:{_core(program)}]", time.time() if now is None else now, " ".join(text.split()),
                                   1 if held else 0)).lastrowid)
    prog, line, at = f"[ap:{_core(program)}]", " ".join(text.split()), (time.time() if now is None else now)
    with store.write("sb") as tx:
        row = tx.execute("SELECT id FROM sb_digest WHERE source_key=?", (key,)).fetchone()
        if row is not None:
            return int(row["id"])
        try:
            return int(tx.execute("INSERT INTO sb_digest(program, at, text, held, source_key) VALUES (?,?,?,?,?)",
                                  (prog, at, line, 1 if held else 0, key)).lastrowid)
        except sqlite3.IntegrityError:   # a concurrent insert won the unique index: its row is the first write
            row = tx.execute("SELECT id FROM sb_digest WHERE source_key=?", (key,)).fetchone()
            if row is None:
                raise
            return int(row["id"])


def queued(store: Store, program: str | None = None) -> list[dict]:
    ensure(store)
    rows = store.read("SELECT * FROM sb_digest WHERE taken_key IS NULL ORDER BY at, id")
    return [dict(r) for r in rows if program is None or _core(r["program"]) == _core(program)]


def block(rows: list[dict], program: str) -> str:
    """The lines under their headers, oldest first, at most MAX_LINES (the rest summed in one line)."""
    def stamp(r):
        return time.strftime("%H:%M", time.gmtime(r["at"]))
    out = []
    for title, part in ((HEADER, [r for r in rows if not r["held"]]), (HELD, [r for r in rows if r["held"]])):
        if not part:
            continue
        shown = part[:MAX_LINES]
        out.append(title)
        out.extend(f"- {stamp(r)} UTC {r['text']}" for r in shown)
        if len(part) > len(shown):
            out.append(f"- … and {len(part) - len(shown)} more: oc.sh switchboard status --program \"{program}\"")
    return "\n".join(out)


def _insert(message: str, text: str) -> str:
    """The digest inside the message, before its label's closing tail (so the label grammar still reads it)."""
    import oc_steer
    tail = oc_steer.LABEL_TAIL.search(message or "")
    if tail is None:
        return f"{message.rstrip()}\n\n{text}"
    return f"{message[:tail.start()].rstrip()}\n\n{text}\n\n{message[tail.start():]}"


def _nothing(state, key=None) -> int:
    return 0


# @beacon[
#   id=engine-sb@Digest,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=The digest (spec VXED27 §17, P16): attach(session, message, program=None) puts the program's queued Switchboard lines (and a held landing under While nobody was here:) inside the next message to its current Conductor, before the label's tail, and returns (message, taken); taken(state, key) marks them taken under that message's key only on a delivered or pending receipt (a refused send leaves them queued). The Door's injected hook (R1: the Door never imports the Switchboard), oc_steer.run and the ignitions call it. attach is its two halves, the owner contract YTGG90 §6.7 names for the formatting and the taken mark: prepare(session, message, program=None) returns the message and exactly the digest_ids inside it, and take(digest_ids, state, key) takes exactly those on delivered or pending; Switchboard._wake(prepared=) sends a prepared message without attaching again.,
# ]
class Digest:
    """The digest on one store; ``meta`` answers which program a session is the current Conductor of."""

    def __init__(self, store: Store, meta=None):
        self.store = store
        self.meta = meta

    def attach(self, session: str, message: str, *, program: str | None = None, stamp=None):
        if stamp is not None:
            self._suspend(session, program, stamp)
        prepared = self.prepare(session, message, program=program)
        ids = prepared["digest_ids"]
        if not ids:
            return message, _nothing

        def taken(state, key=None) -> int:
            return self.take(ids, state, key or session)
        return prepared["message"], taken

    def prepare(self, session: str, message: str, *, program: str | None = None) -> dict:
        """The snapshot half (contract [ap:YTGG90] §6.7): ``{"message": message with the program's queued lines inside
        it, before its label's tail, "digest_ids": exactly those lines' ids}``. The program is the one named, else the
        one ``session`` is the current Conductor of; nothing queued for it: the message unchanged and no ids. Nothing
        is marked: ``take`` does that once the message's receipt is known."""
        rows = queued(self.store)
        programs = list(dict.fromkeys(r["program"] for r in rows))
        if program is not None:
            target = f"[ap:{_core(program)}]" if _core(program) in {_core(p) for p in programs} else None
        else:
            target = next((p for p in programs if self._is_conductor(session, p)), None)
        if target is None:
            return {"message": message, "digest_ids": []}
        mine = [r for r in rows if _core(r["program"]) == _core(target)]
        return {"message": _insert(message, block(mine, target)), "digest_ids": [r["id"] for r in mine]}

    def take(self, digest_ids, state, key) -> int:
        """The taken half: exactly ``digest_ids`` marked taken under ``key`` (the message's) when ``state`` is
        ``delivered`` or ``pending``; refused or unknown leaves them queued. → how many were still queued and are
        taken now."""
        ids = list(digest_ids or ())
        if state not in TAKEN_ON or not ids:
            return 0
        with self.store.write("sb") as tx:
            marks = ",".join("?" * len(ids))
            return tx.execute(f"UPDATE sb_digest SET taken_key=?, taken_at=? WHERE taken_key IS NULL AND id IN "
                              f"({marks})", (str(key), time.time(), *ids)).rowcount

    def _suspend(self, session: str, program: str | None, stamp) -> None:
        """§23.1 at the source: a Manager's word (by the message's own send stamp) on its way to a program's Conductor
        suspends the program's armed commitments now, each with its line queued so it rides on this message."""
        from ..meta.rules import cause
        from . import checks, commitments
        from . import rules as _rules
        if cause(stamp) not in checks.SUSPENDING:
            return
        armed = [c for c in commitments.live(self.store) if c["state"] == "armed"]
        if program is not None:
            mine = [c for c in armed if _core(c["program"]) == _core(program)]
        else:
            mine = [c for c in armed if self._is_conductor(session, c["program"])]
        if not mine:
            return
        rules, why = _rules.load(), f"a Manager's message ({cause(stamp)}) is reaching its Conductor"
        for c in mine:
            commitments.change(self.store, c["id"], "suspended", reason=why)
            add(self.store, c["program"], rules.text("suspended", commitment=c["label"], n=c["id"], why=why))

    def _is_conductor(self, session: str, program: str) -> bool:
        if self.meta is None:
            return False
        try:
            conductor = self.meta.program(program).conductor
        except Exception:  # noqa: BLE001 — unknown: the lines wait for a message that surely reaches it
            return False
        return bool(conductor) and conductor.get("session") == session


def attach(session: str, message: str, *, program: str | None = None, stamp=None):
    """The digest on the live store, for callers outside the engine (``oc_steer``, ``oc_launch``): never a reason a
    message is not sent (an unreadable store attaches nothing), nor a send fails after the fact (its ``taken`` is
    quiet: lines it could not mark stay queued for the next message). ``stamp``: the message's send stamp (a Manager's
    word suspends the program's armed commitments, the line on this message)."""
    try:
        from ..meta import Meta
        store = Store.open()
        message, taken = Digest(store, Meta(store)).attach(session, message, program=program, stamp=stamp)
    except Exception:  # noqa: BLE001 — the digest waits for the next message; the message goes as it is
        return message, _nothing

    def quiet(state, key=None) -> int:
        try:
            return taken(state, key)
        except Exception:  # noqa: BLE001 — still queued: the next message to the Conductor carries them
            return 0
    return message, quiet
