"""What reaches Dan, and when (spec [ap:D0GOY0] §17, §25; Dan's ruling of call 2, [ap:5SZ1TM]): the delivery table
and its one reader.

Every message to the Manager on duty is classed by one table, ``config/delivery.toml`` (data, changed by a reviewed
commit), read here and nowhere else:

- ``at once``   straight to the primary, now;
- ``batch``     the inbox role's next batch, within the table's window (15 minutes, always);
- ``log only``  journalled (``oc.sh inbox_agent log`` prints it), never sent.

What a caller learns:

- ``classify(kinds, *, sender=None, program=None, store=None) → Verdict``: the first row that matches a kind (its
  senders and its program classes too, when the row names them); of several kinds the most urgent verdict. A kind no
  row matches is ``batch``, never ``log only``: when in doubt it reaches the Manager.
- ``kind_of(sender, text)``: a message's kinds from where it is already structured: a notice sender's fixed label
  (``notice``), the allocator's headline kinds (``🎛️ Allocator-NNN → Manager · money · …``), a message opening
  addressed to Dan (``for-dan``) or an RTM halt (``rtm-halt``); None for free text, which the inbox's disposition
  classes (``hold``, ``urgent``, ``done``) with the program's class.
- ``window()``: the batch window, in seconds.
- ``program_class(program, *, store)``: ``waited on`` (the Manager's mark), else ``critical`` (its typed allocator
  queue entry, read through ``Room.allocator_queue``), else None.
- The mark: ``wait_on(store, program, by=)``, ``clear(store, program, by=)``, ``waits(store)``, ``waited_on``; a
  finish the ring sends at once clears it (``oc_inbox_agent.ring``).
- ``render()``: the table in words, as the inbox's job page carries it (``oc.sh standing delivery``).

What it hides: the file and its checks (an unknown key, kind, sender, program class or class refuses to load, loudly),
read once per process (the code that parses the table is the code that runs it: a changed table takes effect when the
process that reads it starts, the keeper at its restart, a command at once), the first-match order, how a program's
class is read (the mark in ``seats_waits``; the typed allocator queue through ``Room.allocator_queue`` over read-only
SQLite, read at most every five minutes per process, and never under test), and the allocator's headline grammar.
"""
from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
import os
from pathlib import Path
import re
import time
import tomllib

TABLE_PATH = Path(__file__).resolve().parents[3] / "config" / "delivery.toml"
TABLE_ENV = "OC_DELIVERY_TABLE"     # another table file (tests)
STATUS_PAGE_ENV = "OC_STATUS_PAGE"  # "off": the status page is never read (tests): no program is then critical

AT_ONCE, BATCH, LOG_ONLY = "at once", "batch", "log only"
CLASSES = (AT_ONCE, BATCH, LOG_ONLY)                      # most urgent first
WAITED_ON, CRITICAL = "waited on", "critical"
PROGRAM_CLASSES = (WAITED_ON, CRITICAL)

# The closed list of message kinds (P7): where each is already structured.
EVENTS = ("socket.landed", "seat.halted", "seat.gone", "seat.failed", "seat.stalled", "seat.rested",
          "seat.waiting")  # a watch's verdicts (§15.3; seat.failed: a turn that ended on an error, [ap:Q6S2S2])
ALLOCATOR_KINDS = ("money", "runaway", "spike", "wall", "login", "drift", "stuck", "start?")   # its headline kinds
MARKERS = ("for-dan", "rtm-halt")                    # a message opening addressed to Dan, or an RTM question · halt
DISPOSITIONS = ("hold", "urgent", "done")            # the inbox's: hold, hold --urgent, done
KINDS = EVENTS + ("notice", "finding", "watch-item") + ALLOCATOR_KINDS + MARKERS + DISPOSITIONS
ALLOCATOR = "Seat allocator"
ENGINE_CHECK = "Engine check"                        # oc.sh engine check: oc-engine stopped passing, and passes again
NOTICE_SENDERS = (ALLOCATOR, "Daily archive", "Command memory cap", "Subscription meter check", "Claude login monitor",
                  "Sentinel tripwire", ENGINE_CHECK)   # the notice senders' fixed labels (H2 [ap:KE13RM])

_HEADLINE = re.compile(r"^\s*🎛️?\s*Allocator-\d+\s*(?:→|->)\s*Manager\s*·\s*(?P<kinds>[^·\n]+?)\s*·")
_FOR_DAN = re.compile(r"^(?:message for dan|for dan)\b", re.I)
_RTM_HALT = re.compile(r"^rtm question\s*·\s*halt\b", re.I)
_OPENING = re.compile(r"^[\s>*_#`]+")
_DURATION = re.compile(r"^(\d+(?:\.\d+)?)([smh])$")
_AP = re.compile(r"\[?ap:([A-Za-z0-9]{4,})\]?", re.I)

SCHEMA_NAME = "seats.waits"
SCHEMA = (("CREATE TABLE seats_waits(program TEXT PRIMARY KEY, set_at REAL NOT NULL, set_by TEXT, cleared_at REAL, "
           "cleared_by TEXT)",),)
CRITICAL_TTL, CRITICAL_RETRY = 300.0, 60.0           # the status page, read at most this often (unreadable: retried)
UNREAD_WINDOW = 15 * 60                              # only while the table cannot be read (an install error): Dan's


class TableError(ValueError):
    """The delivery table says something the loader does not accept; nothing is loaded."""


@dataclass(frozen=True)
class Row:
    kinds: tuple[str, ...]
    cls: str
    senders: tuple[str, ...] = ()
    programs: tuple[str, ...] = ()
    why: str = ""


@dataclass(frozen=True)
class Verdict:
    """One message's class: the row that decided it (``row`` None: no row matched, the doubt rule's batch)."""
    cls: str
    kind: str | None
    row: int | None
    why: str
    program_class: str | None = None


@dataclass(frozen=True)
class Table:
    rows: tuple[Row, ...]
    window: float                                   # seconds
    path: Path | None = None

    def classify(self, kinds, *, sender: str | None = None,
                 program_class: str | None | Callable[[], str | None] = None) -> Verdict:
        """The most urgent verdict among ``kinds`` (one kind or several); ``program_class`` may be a callable, read
        only when a row that names program classes is reached."""
        kinds = (kinds,) if isinstance(kinds, str) else tuple(k for k in (kinds or ()) if k)
        read: dict = {}

        def klass():
            if "value" not in read:
                read["value"] = program_class() if callable(program_class) else program_class
            return read["value"]

        verdicts = [self._one(kind, sender, klass) for kind in kinds] or [self._doubt(None)]
        return min(verdicts, key=lambda v: CLASSES.index(v.cls))

    def _one(self, kind: str, sender, klass) -> Verdict:
        for number, row in enumerate(self.rows, 1):
            if kind not in row.kinds or (row.senders and sender not in row.senders):
                continue
            if row.programs and klass() not in row.programs:
                continue
            return Verdict(row.cls, kind, number, row.why, klass() if row.programs else None)
        return self._doubt(kind)

    @staticmethod
    def _doubt(kind) -> Verdict:
        return Verdict(BATCH, kind, None, f"no row names {kind!r}: batch, so that it still reaches the Manager"
                       if kind else "no kind: batch, so that it still reaches the Manager")


# ---------------------------------------------------------------------------------------------- the table

_LOADED: dict = {}   # this process's one reading of each table file: its Table, or the words of the TableError it raised


def load(path: str | os.PathLike | None = None) -> Table:
    """The table at ``path`` (default ``$OC_DELIVERY_TABLE``, else ``config/delivery.toml``), read once per process:
    the first call reads and checks it with the code this process runs, and every later call answers from that one
    reading, never from the file again; a table that could not be read raises its TableError every time. A changed
    table takes effect when the process that reads it starts (the keeper at its restart, a command at once), so a
    running process never meets a table newer than its code."""
    where = Path(path or os.environ.get(TABLE_ENV) or TABLE_PATH)
    found = _LOADED.get(str(where))
    if found is None:
        found = _LOADED[str(where)] = _read(where)
    if isinstance(found, str):
        raise TableError(found)   # a fresh error each time: one raised again would grow its traceback every pass
    return found


def _read(where: Path) -> Table | str:
    """The table at ``where``, or why it could not be read."""
    try:
        return parse(tomllib.loads(where.read_text(encoding="utf-8")), where)
    except (OSError, tomllib.TOMLDecodeError) as error:
        return f"{where}: {error}"
    except TableError as error:
        return str(error)


def parse(data, where: Path | None = None) -> Table:
    """A table from already-read TOML data, with every check ``load`` makes."""
    origin = str(where or "the delivery table")
    _keys(data, ("window", "row"), origin, required=("window", "row"))
    window = _seconds(data["window"], f"{origin} window")
    rows = data["row"]
    if not isinstance(rows, list) or not rows or any(not isinstance(r, dict) for r in rows):
        raise TableError(f"{origin}: row is a list of [[row]] tables")
    return Table(tuple(_row(r, f"{origin} row {n}") for n, r in enumerate(rows, 1)), window, where)


def _row(body: dict, where: str) -> Row:
    _keys(body, ("kinds", "class", "senders", "programs", "why"), where, required=("kinds", "class", "why"))
    kinds = _names(body["kinds"], KINDS, f"{where} kinds", required=True)
    if body["class"] not in CLASSES:
        raise TableError(f"{where}: class {body['class']!r} is not one of {', '.join(CLASSES)}")
    if not isinstance(body["why"], str) or not body["why"].strip():
        raise TableError(f"{where}: why says, in words, which messages the row sends")
    return Row(kinds, body["class"], _names(body.get("senders", []), NOTICE_SENDERS, f"{where} senders"),
               _names(body.get("programs", []), PROGRAM_CLASSES, f"{where} programs"), " ".join(body["why"].split()))


def _names(values, allowed, where: str, *, required: bool = False) -> tuple[str, ...]:
    if not isinstance(values, list) or any(not isinstance(v, str) for v in values) or (required and not values):
        raise TableError(f"{where}: a list of names")
    unknown = [v for v in values if v not in allowed]
    if unknown:
        raise TableError(f"{where}: unknown {', '.join(map(repr, unknown))} (the closed list: {', '.join(allowed)})")
    return tuple(values)


def _keys(body, allowed, where: str, *, required=()) -> None:
    if not isinstance(body, dict):
        raise TableError(f"{where}: a table")
    unknown = sorted(set(body) - set(allowed))
    if unknown:
        raise TableError(f"{where}: unknown key(s) {', '.join(unknown)} (allowed: {', '.join(allowed)})")
    missing = [k for k in required if k not in body]
    if missing:
        raise TableError(f"{where}: missing {', '.join(missing)}")


def _seconds(value, where: str) -> float:
    m = _DURATION.match(value) if isinstance(value, str) else None
    if not m or float(m[1]) <= 0:
        raise TableError(f"{where}: a duration such as \"15m\", not {value!r}")
    return float(m[1]) * {"s": 1, "m": 60, "h": 3600}[m[2]]


# @beacon[
#   id=engine-seats@classify,
#   slice_labels=opc-engine,opc-desk-delivery,
#   kind=ast,
#   comment=The one classifier of what reaches Dan (§17, Dan's ruling [ap:5SZ1TM]): kinds (a watch's event, a notice sender's label or the allocator's headline kind, a message opening for Dan or an RTM halt, the inbox's disposition) + sender + the program's class (waited on: the Manager's mark; critical: its status-page entry) → at once · batch · log only, from config/delivery.toml as this process loaded it once (load: never read again while it runs), first matching row; several kinds: the most urgent; no row: batch (doubt reaches the Manager, never log only); a table this process could not read: batch, said in the verdict (the keeper's heartbeat carries the error).,
# ]
def classify(kinds, *, sender: str | None = None, program: str | None = None, store=None,
             table: Table | None = None) -> Verdict:
    """The delivery table's verdict for one message (its program's class read only when a row needs it), from the
    table this process loaded once. A table that cannot be read is an install error, said in the verdict (and by the
    keeper's heartbeat); the message still reaches the Manager (batch)."""
    try:
        table = table or load()
    except TableError as error:
        first = (kinds,) if isinstance(kinds, str) else tuple(kinds or ()) or (None,)
        return Verdict(BATCH, first[0], None, f"the delivery table could not be read ({error}): batch, so that it "
                                              "still reaches the Manager")
    return table.classify(kinds, sender=sender, program_class=lambda: program_class(program, store=store))


# @beacon[
#   id=engine-seats@window,
#   slice_labels=opc-engine,opc-desk-delivery,
#   kind=ast,
#   comment=The batch window in seconds: the delivery table's own, always; Dan's fifteen minutes when the table cannot be read, so a broken install never stops the batch.,
# ]
def window(table: Table | None = None) -> float:
    """The batch window in seconds: the table's, always (no posture read); Dan's 15 minutes when the table cannot be
    read, so that a broken install never stops the batch."""
    try:
        return (table or load()).window
    except TableError:
        return UNREAD_WINDOW


# @beacon[
#   id=engine-seats@kind_of,
#   slice_labels=opc-engine,opc-desk-delivery,
#   kind=ast,
#   comment=A message's kinds from where it is already structured, else None for free text: the allocator's headline kinds by one regular expression, a known notice sender's notice, or a message opening addressed to Dan or an RTM halt by regular expressions. The delivery table classifies on these.,
# ]
def kind_of(sender: str | None, text: str | None) -> tuple[str, ...] | None:
    """A message's kinds from where it is already structured, or None for free text (the inbox's disposition classes
    it). The allocator's: its headline's kinds (``🎛️ Allocator-NNN → Manager · ‹kind›[ | ‹kind›] · …``), else
    ``notice``; any other notice sender's: ``notice``; anyone else's: a message opening addressed to Dan or an RTM
    halt, else None."""
    body = str(text or "")
    if sender == ALLOCATOR:
        m = _HEADLINE.match(body)
        found = tuple(k.strip().lower() for k in m.group("kinds").split("|") if k.strip()) if m else ()
        return found or ("notice",)
    if sender in NOTICE_SENDERS:
        return ("notice",)
    opening = _OPENING.sub("", body)
    if _RTM_HALT.match(opening):
        return ("rtm-halt",)
    if _FOR_DAN.match(opening):
        return ("for-dan",)
    return None


# ---------------------------------------------------------------------------------------------- a program's class

def program_class(program: str | None, *, store=None) -> str | None:
    """``waited on`` (the Manager's mark), else ``critical`` (its status-page entry says so), else None. ``store``
    may be a callable that opens it, called only here (a caller that rarely needs the mark opens no store)."""
    core = _core(program)
    if core is None:
        return None
    store = store() if callable(store) else store
    if store is not None and waited_on(store, program):
        return WAITED_ON
    return CRITICAL if core in (critical_programs() or ()) else None


_CRITICAL: dict = {"at": None, "cores": None}


# @beacon[
#   id=engine-seats@critical_programs,
#   slice_labels=opc-engine,opc-allocator,
#   kind=ast,
#   comment=The AP cores of the typed allocator queue's critical entries, read through Room.allocator_queue over one read-only SQLite snapshot at most every five minutes per process; any unreadable or unimported allocator storage means nobody is critical until the next read (their messages ride the batch, never silence) or under test (OC_STATUS_PAGE=off). Zero Workflowy HTTP.,
# ]
def critical_programs(*, now: float | None = None) -> frozenset[str] | None:
    """The AP cores of the allocator queue's ``class: critical`` entries through read-only SQLite, at most every five
    minutes per process; None when storage cannot be read (no program is then critical: its messages ride the batch,
    never silence) or under test (``OC_STATUS_PAGE=off``)."""
    if os.environ.get(STATUS_PAGE_ENV) == "off":
        return None
    now = time.time() if now is None else now
    last = _CRITICAL["at"]
    if last is not None and now - last < (CRITICAL_TTL if _CRITICAL["cores"] is not None else CRITICAL_RETRY):
        return _CRITICAL["cores"]
    try:
        from engine.room import Room
        room = Room.open()
        try:
            answer = room.allocator_queue(class_name=CRITICAL)
        finally:
            room.store.close()
        if not answer.get("ok") or answer.get("error"):
            raise RuntimeError((answer.get("error") or {}).get("message") or "unknown coverage")
        cores = frozenset(core for row in answer.get("items") or ()
                          if (core := _core(row.get("program"))))
    except Exception:  # noqa: BLE001 — unreadable: nobody is critical until the next read
        cores = None
    _CRITICAL.update(at=now, cores=cores)
    return cores


# ---------------------------------------------------------------------------------------------- the mark

def ensure(store) -> None:
    store.schema(SCHEMA_NAME, SCHEMA)


def program_key(program) -> str:
    """A program root as the mark stores it (``[ap:CORE]``); anything else is refused."""
    core = _core(program)
    if core is None:
        raise ValueError(f"{program!r} is not a program root ([ap:…])")
    return f"[ap:{core}]"


# @beacon[
#   id=engine-seats@wait_on,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=Dan is waiting on a program: the Manager's mark (oc.sh standing wait-on "[ap:PROG]"; --clear clears it), one row per program in seats_waits; while it stands the program's class is "waited on", so its finish, HALT, death or error stop (seat.failed) reaches the primary at once, and its question at once to the Desk first (engine.seats.batch._desk_first: what the Desk does not take reaches the primary at once). The ring that sends its finish at once clears it (oc_inbox_agent.ring), by itself.,
# ]
def wait_on(store, program, *, by: str | None = None, now: float | None = None) -> dict:
    """Set the mark (again: a new since) → the mark."""
    key, at = program_key(program), time.time() if now is None else now
    ensure(store)
    with store.write("seats") as tx:
        tx.execute("INSERT INTO seats_waits(program, set_at, set_by) VALUES (?,?,?) ON CONFLICT(program) DO UPDATE "
                   "SET set_at=excluded.set_at, set_by=excluded.set_by, cleared_at=NULL, cleared_by=NULL",
                   (key, at, by))
    return {"program": key, "set_at": at, "set_by": by}


def clear(store, program, *, by: str | None = None, now: float | None = None) -> dict | None:
    """Clear the mark → the cleared mark, or None when the program was not waited on."""
    key, at = program_key(program), time.time() if now is None else now
    ensure(store)
    with store.write("seats") as tx:
        row = tx.execute("SELECT * FROM seats_waits WHERE program=? AND cleared_at IS NULL", (key,)).fetchone()
        if row is None:
            return None
        tx.execute("UPDATE seats_waits SET cleared_at=?, cleared_by=? WHERE program=?", (at, by, key))
    return {**dict(row), "cleared_at": at, "cleared_by": by}


def waits(store) -> list[dict]:
    """The programs Dan is waiting on now, oldest mark first."""
    ensure(store)
    return [dict(r) for r in store.read("SELECT * FROM seats_waits WHERE cleared_at IS NULL ORDER BY set_at")]


def waited_on(store, program) -> bool:
    core = _core(program)
    if core is None:
        return False
    ensure(store)
    return bool(store.read("SELECT 1 FROM seats_waits WHERE program=? AND cleared_at IS NULL", (f"[ap:{core}]",)))


def prune(store, old: float) -> int:
    """Cleared marks older than ``old`` leave the store (housekeeping) → how many."""
    ensure(store)
    with store.write("seats") as tx:
        return tx.execute("DELETE FROM seats_waits WHERE cleared_at IS NOT NULL AND cleared_at < ?", (old,)).rowcount


# ---------------------------------------------------------------------------------------------- the table in words

def render(table: Table | None = None) -> str:
    """The table as the inbox's job page carries it: each class with its rows' words, in the table's order."""
    table = table or load()
    minutes = f"{table.window / 60:g} minutes"
    heads = {AT_ONCE: "**At once**, straight to the primary:",
             BATCH: f"**In the batch**, within {minutes} (the window, always):",
             LOG_ONLY: "**Log only**, never sent (`oc.sh inbox_agent log` shows it):"}
    lines = []
    for cls in CLASSES:
        rows = [r for r in table.rows if r.cls == cls]
        if rows:
            lines.append(heads[cls])
            lines += [f"- {r.why}" for r in rows]
    lines.append("Anything no row names goes in the batch: when in doubt it reaches the Manager.")
    return "\n".join(lines)


def _core(handle) -> str | None:
    m = _AP.search(str(handle or ""))
    return m.group(1).upper() if m else None
