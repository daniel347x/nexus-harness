"""Manager fork reports and their reported programs, in one schema (Tail Packet 3 · `H23 / W6-Seats-Launch`).

``SCHEMA_NAME = "seats.forks"`` owns two tables inside the existing ``seats`` module (zero table or schema-name
collision with ``seats.tenures`` or the queue's Step 4):

- ``seats_fork_reports``: one committed report per Manager fork — the Manager-Session it belongs to, its kind, the
  six-value route, the absorbed ``RING: NOW | AT END`` doorbell fact (``ring_mode``/``ring_reason``), the receipt and
  human-page Anchor Points, the pending-program tail, and a ``version`` for compare-and-set.
- ``seats_fork_programs``: the ``Programs:`` rows the report named, one per ``seq``, each with its disposition.

``ForkReports.record`` is the only writer: one ``Store.write("seats")`` transaction validates every value through the
H19 codecs and ``seat_roles``, applies the ``expected_version`` CAS, replaces the program rows, and emits the
``fork.reported`` journal fact. ``render_report_markdown`` is the pure one-way renderer a caller writes to Workflowy:
it never reads back, never guesses, and never emits a ``Worker:`` line.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
import time
from typing import Any

from ..store import Store, StoreError
from anchor_ids import parse_handle
from session_ids import parse_session_id
import seat_roles

SCHEMA_NAME = "seats.forks"

FORKS_SCHEMA: tuple[tuple[str, ...], ...] = (
    # 1 · the report (one per fork) and the programs it named
    (
        "CREATE TABLE IF NOT EXISTS seats_fork_reports ("
        "fork_session TEXT PRIMARY KEY, "
        "manager_session_num INTEGER NOT NULL CHECK(manager_session_num >= 1), "
        "manager_session_sub TEXT NOT NULL DEFAULT '' "
        "CHECK(manager_session_sub = '' OR (length(manager_session_sub) = 1 AND manager_session_sub GLOB '[a-z]')), "
        "manager_session_id TEXT NOT NULL, "
        "fork_kind TEXT NOT NULL CHECK(fork_kind IN ('quick_fork', 'forklift')), "
        "route_kind TEXT NOT NULL CHECK(route_kind IN ('steered', 'waiting', 'ask_dan', 'launched', 'boom', 'done')), "
        "route_summary TEXT, "
        "ring_mode TEXT NULL CHECK(ring_mode IS NULL OR ring_mode IN ('now', 'at_end')), "
        "ring_reason TEXT, "
        "receipt_ap TEXT CHECK(receipt_ap IS NULL OR (substr(receipt_ap, 1, 4) = '[ap:' "
        "AND substr(receipt_ap, -1, 1) = ']' AND length(receipt_ap) >= 7)), "
        "human_page_ap TEXT CHECK(human_page_ap IS NULL OR (substr(human_page_ap, 1, 4) = '[ap:' "
        "AND substr(human_page_ap, -1, 1) = ']' AND length(human_page_ap) >= 7)), "
        "pending_program_ap TEXT CHECK(pending_program_ap IS NULL OR (substr(pending_program_ap, 1, 4) = '[ap:' "
        "AND substr(pending_program_ap, -1, 1) = ']' AND length(pending_program_ap) >= 7)), "
        "pending_reason TEXT, "
        "reported_at REAL NOT NULL, "
        "version INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1))",
        "CREATE INDEX IF NOT EXISTS seats_fork_reports_manager_idx "
        "ON seats_fork_reports(manager_session_num DESC, manager_session_sub ASC, reported_at DESC)",
        "CREATE INDEX IF NOT EXISTS seats_fork_reports_receipt_idx "
        "ON seats_fork_reports(receipt_ap) WHERE receipt_ap IS NOT NULL",
        "CREATE TABLE IF NOT EXISTS seats_fork_programs ("
        "fork_session TEXT NOT NULL REFERENCES seats_fork_reports(fork_session) ON DELETE CASCADE, "
        "seq INTEGER NOT NULL CHECK(seq >= 1), "
        "program_ap TEXT CHECK(program_ap IS NULL OR (substr(program_ap, 1, 4) = '[ap:' "
        "AND substr(program_ap, -1, 1) = ']' AND length(program_ap) >= 7)), "
        "disposition TEXT NOT NULL CHECK(disposition IN ('engaged', 'resumed', 'created', 'declined', 'none')), "
        "note TEXT, "
        "PRIMARY KEY(fork_session, seq))",
        "CREATE INDEX IF NOT EXISTS seats_fork_programs_program_idx "
        "ON seats_fork_programs(program_ap, fork_session) WHERE program_ap IS NOT NULL",
    ),
)


class SeatsForkError(StoreError):
    """A fork report read or write failed loudly; nothing changed."""


class SeatsConflict(SeatsForkError):
    """A compare-and-set found another version: someone else wrote first; nothing changed."""


class SeatsInvalidForkReport(SeatsForkError, ValueError):
    """A report names a value the schema or the registries refuse; nothing was written."""


def ensure(store: Store) -> None:
    """Bring ``seats.forks`` to its one schema step; additive and idempotent."""
    store.schema(SCHEMA_NAME, FORKS_SCHEMA)


def _session(value: Any, where: str) -> str:
    """Validate one runtime session id and return its canonical spelling."""
    try:
        return parse_session_id(value).canonical_id
    except (TypeError, ValueError) as error:
        raise SeatsInvalidForkReport(f"{where} is not a runtime session id: {value!r}") from error


def _ap(value: Any, where: str) -> str | None:
    """Validate one optional Anchor Point handle and return its canonical spelling."""
    if value is None:
        return None
    try:
        handle = parse_handle(value)
    except (TypeError, ValueError) as error:
        raise SeatsInvalidForkReport(f"{where} is not a handle: {value!r}") from error
    if handle.kind != "ap":
        raise SeatsInvalidForkReport(f"{where} must be an [ap:CORE] Anchor Point, not {value!r}")
    return handle.canonical


def _manager_num(value: Any) -> int:
    """Validate the Manager-Session ordinal: a real int of at least 1, never a bool or a string."""
    if type(value) is not int or value < 1:
        raise SeatsInvalidForkReport(f"manager_session_num must be an int >= 1, not {value!r}")
    return value


def _manager_sub(value: Any) -> str:
    """Validate the Manager-Session sub-ordinal: empty, or one lowercase ASCII letter."""
    text = "" if value is None else str(value)
    if text == "":
        return ""
    if len(text) == 1 and "a" <= text <= "z":
        return text
    raise SeatsInvalidForkReport(f"manager_session_sub must be '' or one [a-z], not {value!r}")


def _enum(value: Any, allowed: Sequence[str], where: str) -> str:
    """Validate one closed-vocabulary value against the registry the schema also checks."""
    text = "" if value is None else str(value)
    if text not in allowed:
        raise SeatsInvalidForkReport(f"{where} must be one of {', '.join(allowed)}, not {value!r}")
    return text


def _program_rows(programs: Sequence[Mapping[str, Any]] | None) -> list[tuple[str | None, str, str | None]]:
    """Validate the reported programs into their ``(program_ap, disposition, note)`` rows."""
    rows: list[tuple[str | None, str, str | None]] = []
    for item in programs or ():
        if not isinstance(item, Mapping):
            raise SeatsInvalidForkReport(f"a reported program must be a mapping, not {item!r}")
        disposition = _enum(item.get("disposition"), seat_roles.program_dispositions(), "program disposition")
        program_ap = _ap(item.get("program_ap"), "program_ap")
        note = item.get("note")
        rows.append((program_ap, disposition, None if note is None else str(note)))
    return rows


class ForkReports:
    """The fork-report table's writer and its static readers."""

    def __init__(self, store: Store, *, clock: Any = time.time):
        self.store = store
        self.clock = clock
        if not getattr(store, "read_only", False):
            ensure(store)

    # @beacon[
    #   id=engine-seats@ForkReports.record,
    #   slice_labels=opc-fork-lane,opc-engine,opc-claude-seats,
    #   kind=ast,
    #   comment=Atomic CAS writer for seats_fork_reports + seats_fork_programs + fork.reported event in one Store.write("seats") transaction.,
    # ]
    def record(self, fork_session: Any, *, manager_session_num: Any, manager_session_sub: Any = "",
               manager_session_id: Any, fork_kind: Any, route_kind: Any, route_summary: Any = None,
               ring_mode: Any = None, ring_reason: Any = None, receipt_ap: Any = None, human_page_ap: Any = None,
               pending_program_ap: Any = None, pending_reason: Any = None,
               programs: Sequence[Mapping[str, Any]] = (), reported_at: Any = None,
               expected_version: Any = None, source: str = "cmd_report") -> dict[str, Any]:
        """Commit one fork report and its programs, replacing any earlier row of the same fork.

        Every value is validated before the transaction opens, so a refused report writes nothing. Inside one
        ``Store.write("seats")``: the existing row (if any) is compared against ``expected_version`` (``SeatsConflict``
        on a mismatch; a missing row accepts only ``0``), ``version`` advances by one (or starts at 1), the program
        rows are replaced 1..N, and ``fork.reported`` is emitted beside them. → the committed row plus ``programs``.
        """
        session = _session(fork_session, "fork_session")
        manager_id = _session(manager_session_id, "manager_session_id")
        num = _manager_num(manager_session_num)
        sub = _manager_sub(manager_session_sub)
        kind = _enum(fork_kind, seat_roles.fork_kinds(), "fork_kind")
        route = _enum(route_kind, seat_roles.route_kinds(), "route_kind")
        ring = None if ring_mode is None else _enum(ring_mode, ("now", "at_end"), "ring_mode")
        receipt = _ap(receipt_ap, "receipt_ap")
        human = _ap(human_page_ap, "human_page_ap")
        pending = _ap(pending_program_ap, "pending_program_ap")
        rows = _program_rows(programs)
        summary = None if route_summary is None else str(route_summary)
        ring_text = None if ring_reason is None else str(ring_reason)
        pending_text = None if pending_reason is None else str(pending_reason)
        at = float(self.clock() if reported_at is None else reported_at)
        expected = None if expected_version is None else int(expected_version)
        with self.store.write("seats") as tx:
            existing = tx.execute("SELECT version FROM seats_fork_reports WHERE fork_session = ?",
                                  (session,)).fetchone()
            if existing is not None:
                if expected is not None and int(existing["version"]) != expected:
                    raise SeatsConflict(f"{session}: report version {int(existing['version'])} is not the expected "
                                        f"{expected}; nothing was written")
                version = int(existing["version"]) + 1
                tx.execute(
                    "UPDATE seats_fork_reports SET manager_session_num = ?, manager_session_sub = ?, "
                    "manager_session_id = ?, fork_kind = ?, route_kind = ?, route_summary = ?, ring_mode = ?, "
                    "ring_reason = ?, receipt_ap = ?, human_page_ap = ?, pending_program_ap = ?, pending_reason = ?, "
                    "reported_at = ?, version = ? WHERE fork_session = ?",
                    (num, sub, manager_id, kind, route, summary, ring, ring_text, receipt, human, pending,
                     pending_text, at, version, session),
                )
            else:
                if expected is not None and expected != 0:
                    raise SeatsConflict(f"{session}: no report exists, so only expected_version 0 applies, "
                                        f"not {expected}; nothing was written")
                version = 1
                tx.execute(
                    "INSERT INTO seats_fork_reports(fork_session, manager_session_num, manager_session_sub, "
                    "manager_session_id, fork_kind, route_kind, route_summary, ring_mode, ring_reason, receipt_ap, "
                    "human_page_ap, pending_program_ap, pending_reason, reported_at, version) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (session, num, sub, manager_id, kind, route, summary, ring, ring_text, receipt, human, pending,
                     pending_text, at, version),
                )
            tx.execute("DELETE FROM seats_fork_programs WHERE fork_session = ?", (session,))
            for seq, (program_ap, disposition, note) in enumerate(rows, 1):
                tx.execute(
                    "INSERT INTO seats_fork_programs(fork_session, seq, program_ap, disposition, note) "
                    "VALUES (?,?,?,?,?)",
                    (session, seq, program_ap, disposition, note),
                )
            tx.event(
                "fork.reported", session=session, subject=receipt or session,
                body={"fork_session": session, "manager_session_num": num, "manager_session_sub": sub,
                      "fork_kind": kind, "route_kind": route, "ring_mode": ring, "version": version,
                      "source": source},
            )
            row = tx.execute("SELECT * FROM seats_fork_reports WHERE fork_session = ?", (session,)).fetchone()
            stored = tx.execute(
                "SELECT seq, program_ap, disposition, note FROM seats_fork_programs "
                "WHERE fork_session = ? ORDER BY seq", (session,),
            ).fetchall()
        return {**dict(row), "programs": [dict(item) for item in stored]}

    @staticmethod
    def get(store: Store, fork_session: str) -> dict[str, Any] | None:
        """One committed report with its programs, or None; never writes."""
        if not store.table_exists("seats_fork_reports"):
            return None
        found = store.read("SELECT * FROM seats_fork_reports WHERE fork_session = ?", (fork_session,))
        if not found:
            return None
        report = dict(found[0])
        report["programs"] = [dict(item) for item in store.read(
            "SELECT seq, program_ap, disposition, note FROM seats_fork_programs "
            "WHERE fork_session = ? ORDER BY seq", (fork_session,))]
        return report

    @staticmethod
    def list_reports(store: Store, *, manager_session_num: int | None = None, program_ap: str | None = None,
                     limit: int = 20) -> list[dict[str, Any]]:
        """The newest reports, optionally for one Manager Session or naming one program; never writes."""
        if not store.table_exists("seats_fork_reports"):
            return []
        where: list[str] = []
        args: list[Any] = []
        if manager_session_num is not None:
            where.append("r.manager_session_num = ?")
            args.append(int(manager_session_num))
        if program_ap is not None:
            where.append("r.fork_session IN (SELECT fork_session FROM seats_fork_programs WHERE program_ap = ?)")
            args.append(program_ap)
        clause = f" WHERE {' AND '.join(where)}" if where else ""
        args.append(int(limit))
        found = store.read(
            "SELECT r.* FROM seats_fork_reports r" + clause
            + " ORDER BY r.manager_session_num DESC, r.manager_session_sub ASC, r.reported_at DESC LIMIT ?",
            tuple(args),
        )
        reports: list[dict[str, Any]] = []
        for row in found:
            report = dict(row)
            report["programs"] = [dict(item) for item in store.read(
                "SELECT seq, program_ap, disposition, note FROM seats_fork_programs "
                "WHERE fork_session = ? ORDER BY seq", (report["fork_session"],))]
            reports.append(report)
        return reports


def render_report_markdown(record: Mapping[str, Any]) -> str:
    """Render one committed report as the human-readable Workflowy receipt note; deterministic and one-way.

    The five shapes a pre-cutover fork_wait read stay in the same order and spelling — the receipt Anchor Point,
    ``ROUTE:`` with its summary and pending tail, ``For the human →``, ``RING:``, and the ``Programs:`` bullets — so a
    receipt renders identically every time and no reader can find a prose fact here that SQLite does not hold.
    """
    lines: list[str] = []
    receipt = record.get("receipt_ap")
    if receipt:
        lines.append(str(receipt))
    route = str(record.get("route_kind") or "done")
    head = f"ROUTE: {route.upper()}"
    summary = record.get("route_summary")
    if summary:
        head += f" · {summary}"
    pending = record.get("pending_program_ap")
    if pending:
        head += f" → {pending} (pending)"
    lines.append(head)
    if pending and record.get("pending_reason"):
        lines.append(str(record["pending_reason"]))
    human = record.get("human_page_ap")
    if human:
        lines.append(f"For the human → {human}")
    ring = record.get("ring_mode")
    if ring:
        lines.append(f"RING: {'NOW' if ring == 'now' else 'AT END'}"
                     + (f" · {record['ring_reason']}" if record.get("ring_reason") else ""))
    lines.append("Programs:")
    programs = record.get("programs") or ()
    if not programs:
        lines.append("- none")
    else:
        for item in programs:
            text = f"- {item.get('disposition')}"
            if item.get("program_ap"):
                text += f" {item['program_ap']}"
            if item.get("note"):
                text += f" · {item['note']}"
            lines.append(text)
    return "\n".join(lines) + "\n"
