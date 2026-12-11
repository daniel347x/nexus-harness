"""The digest, retired: its ``sb_digest`` table is dropped by W2-C P3.

What a caller learns:

- ``add(store, program, text, *, held=False, now=None, key=None)``: a no-op returning 0; nothing is queued here any
  more. The live queue is the mailbox: a ``kind='note'`` ``msg_messages`` row, delivered with the program's next
  message (``Switchboard._queue_note`` writes those).
- ``queued(store, program=None)``: read-only pending ``kind='note'`` Mail rows, shaped like the old digest rows, or
  ``[]`` when the mailbox table is not there yet.
- ``attach(session, message, *, program=None, stamp=None) → (message, nothing)``: the message goes unchanged; a
  Manager's ``stamp`` still suspends the program's armed commitments (the one write it keeps). ``prepare`` returns
  ``{"message": message, "digest_ids": []}`` and ``take`` marks nothing, so ``oc_steer``, ``oc_launch`` and the
  return lanes keep their call shape and add nothing.

What it hides: nothing writes or consumes a digest line on a send path any more; the class and module functions stay
as shape-compatible no-ops for callers outside the engine that still import them.
"""
from __future__ import annotations

import time

from ..store import Store

HEADER = "From the Switchboard, not Dan · since you last looked:"
HELD = "While nobody was here:"
MAX_LINES = 20
TAKEN_ON = ("delivered", "pending")


def _core(handle) -> str | None:
    import re
    m = re.search(r"\[?ap:([A-Za-z0-9]+)\]?", str(handle or ""))
    return m.group(1).upper() if m else None


def _ap(value) -> str | None:
    """One ``[ap:CORE]`` handle for a mailbox program field (None when the value names no core)."""
    core = _core(value)
    return f"[ap:{core}]" if core else None


def _has_mailbox(store) -> bool:
    """Whether the store already carries the mailbox's message table (an unreadable store has none)."""
    if store is None:
        return False
    try:
        return bool(store.read("SELECT 1 FROM sqlite_master WHERE type='table' AND name='msg_messages'"))
    except Exception:  # noqa: BLE001 — an unreadable store queues nothing, as the old digest did
        return False


def add(store: Store, program: str, text: str, *, held: bool = False, now: float | None = None,
        key: str | None = None) -> int:
    """Retired writer: nothing is queued here any more; ``Switchboard._queue_note`` writes the live Mail note."""
    return 0


def queued(store: Store, program: str | None = None) -> list[dict]:
    """The program's pending notes from the mailbox, shaped like the old digest rows (``[]`` before the mailbox)."""
    if not _has_mailbox(store):
        return []
    rows = store.read("SELECT id, program, created_at AS at, body AS text, key AS source_key, 0 AS held "
                      "FROM msg_messages WHERE kind='note' AND state='pending' ORDER BY created_at, id")
    core = _core(program)
    return [dict(r) for r in rows if not core or _core(r["program"]) == core]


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


def _nothing(state, key=None) -> int:
    return 0


# @beacon[
#   id=engine-sb@Digest,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=The digest, W2-A's sb_digest writer, fully retired at W2-C P3 (and its sb_digest table dropped): attach(session, message, program=None, stamp=None) returns the message unchanged with a no-op taker (a Manager's stamp still suspends the program's armed commitments, the one write it keeps, each suspension line queued as a with_next Mail note when the injected mailbox is live); prepare returns {"message": message, "digest_ids": []}; take marks nothing; add queues nothing. queued and block stay read-safe over the mailbox's pending notes so out-of-engine callers keep their call shape; no path here writes, reads or consumes a digest line of its own.,
# ]
class Digest:
    """The digest on one store; W2-C P3 retires its writes (``add``/``prepare``/``take`` are no-ops)."""

    def __init__(self, store: Store, meta=None, mail=None):
        self.store = store
        self.meta = meta
        self.mail = mail               # injected by Switchboard.mail (Guard 2: never imported here); None = no send

    def attach(self, session: str, message: str, *, program: str | None = None, stamp=None):
        """The digest is retired: the message goes unchanged and the taker marks nothing."""
        if stamp is not None:
            self._suspend(session, program, stamp)
        return message, _nothing

    def prepare(self, session: str, message: str, *, program: str | None = None) -> dict:
        """The retired snapshot half: the message unchanged and no digest ids."""
        return {"message": message, "digest_ids": []}

    def take(self, digest_ids, state, key) -> int:
        """The digest is retired: nothing is marked taken."""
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
    message is not sent (an unreadable store attaches nothing), nor a send fails after the fact. ``stamp``: the
    message's send stamp (a Manager's word suspends the program's armed commitments)."""
    try:
        from ..meta import Meta
        store = Store.open()
        message, taken = Digest(store, Meta(store)).attach(session, message, program=program, stamp=stamp)
    except Exception:  # noqa: BLE001 — the message goes as it is
        return message, _nothing

    def quiet(state, key=None) -> int:
        try:
            return taken(state, key)
        except Exception:  # noqa: BLE001 — still quiet
            return 0
    return message, quiet
