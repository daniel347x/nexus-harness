"""The digest (spec [ap:VXED27] §17, P16), retired by P4.

What a caller learns:

- ``add(store, program, text, *, held=False, now=None, key=None)``: a no-op returning 0; the digest queues no line.
- ``attach(session, message, *, program=None, stamp=None) → (message, nothing)``: the message goes unchanged; a
  Manager's ``stamp`` still suspends the program's armed commitments (the one write the digest keeps). ``prepare``
  returns ``{"message": message, "digest_ids": []}`` and ``take`` marks nothing, so the Door's injected hook,
  ``oc_steer.run`` and ``oc_launch`` keep their call shape and add nothing.
- ``queued(store, program=None)`` and ``block(rows, program)`` stay read-safe over ``sb_digest`` so W2-C can drop the
  table cleanly; nothing writes or consumes a digest line on a send path any more.

What it hides: ``sb_digest`` and the taken mark, both retired; W2-C owns the drop.
"""
from __future__ import annotations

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


def _ap(value) -> str | None:
    """One ``[ap:CORE]`` handle for a mailbox program field (None when the value names no core)."""
    core = _core(value)
    return f"[ap:{core}]" if core else None


def add(store: Store, program: str, text: str, *, held: bool = False, now: float | None = None,
        key: str | None = None) -> int:
    """Retired writer (P4): the digest queues nothing any more; kept as its callers' no-op returning 0 until W2-C
    drops ``sb_digest``."""
    return 0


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
#   comment=The digest, W2-A's sb_digest writer, retired by P4: attach(session, message, program=None, stamp=None) returns the message unchanged with a no-op taker (a Manager's stamp still suspends the program's armed commitments, the one write it keeps, each suspension line queued as a with_next Mail note when the injected mailbox is live); prepare returns {"message": message, "digest_ids": []}; take marks nothing. queued/block stay read-safe so W2-C can drop sb_digest cleanly; nothing here queues, reads or consumes a digest line on a send path any more.,
# ]
class Digest:
    """The digest on one store; P4 retires its writes (``add``/``prepare``/``take`` are no-ops)."""

    def __init__(self, store: Store, meta=None, mail=None):
        self.store = store
        self.meta = meta
        self.mail = mail               # injected by Switchboard.mail (Guard 2: never imported here); None = no send

    def attach(self, session: str, message: str, *, program: str | None = None, stamp=None):
        """The digest is retired (P4): the message goes unchanged and the taker marks nothing."""
        if stamp is not None:
            self._suspend(session, program, stamp)
        return message, _nothing

    def prepare(self, session: str, message: str, *, program: str | None = None) -> dict:
        """The retired snapshot half (contract [ap:YTGG90] §6.7): the message unchanged and no digest ids."""
        return {"message": message, "digest_ids": []}

    def take(self, digest_ids, state, key) -> int:
        """The digest is retired (P4): nothing is marked taken."""
        return 0

    def _suspend(self, session: str, program: str | None, stamp) -> None:
        """§23.1 at the source: a Manager's word (by the message's own send stamp) on its way to a program's Conductor
        suspends the program's armed commitments now, each with its line queued as a ``with_next`` Mail note when the
        injected mailbox is live, so it rides on this message."""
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
        mail = self.mail
        for c in mine:
            commitments.change(self.store, c["id"], "suspended", reason=why)
            if mail is None or not mail.is_live():
                continue
            prog = _ap(c["program"])
            if not prog:
                continue
            mail.send(key=f"sb:suspend:{c['id']}", kind="note", when="with_next", sender="engine",
                      recipient=f"program:{prog}", program=prog,
                      body=rules.text("suspended", commitment=c["label"], n=c["id"], why=why),
                      authority="system", sender_actor="engine", sender_class="system",
                      author_kind="system_notice", wake_landed=False)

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
