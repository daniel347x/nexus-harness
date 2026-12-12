"""HTML reports, their links and their briefs (Tail Packet 3 §3.2): ``prog.reports``.

What a caller learns:

- ``ReportsStore(store)`` is the one writer of ``prog_reports``, ``prog_report_links`` and ``prog_report_briefs``;
  it applies ``prog.reports`` on a writable store and never touches the cards, rows or W4-D bookkeeping tables.
- The cutover gate is the cards' one: every writer and reader calls ``CardsStore.require_migrated`` first, so an
  unmigrated store raises ``CardsNotMigrated`` (``cards_migration_pending``, exit 75) instead of answering empty.
- Every mutation is one literal ``"prog"`` transaction with a compare-and-set ``version`` (``ProgConflict``) and its
  ``prog.report_changed`` fact in the same transaction.
- ``land_report`` records landing provenance in that same transaction: the first landing stamps an immutable
  ``landed_at`` (``updated_at`` stays null), a relanding preserves ``landed_at`` and stamps ``updated_at``; an optional
  ``landed_by``, ``title``, ``links`` and the latest brief's ``writer_result_text`` commit atomically with it.
- ``get_briefs``, ``get_report`` and ``list_reports`` are the gated read-only readers (brief order, report links,
  optional ``also_program`` membership); none of them scans Workflowy.
- ``render_report_head`` is the deterministic one-way head of one report and its links, never a reader of Workflowy.
"""
from __future__ import annotations

import re
import time
from collections.abc import Mapping
from typing import Any, Callable, Sequence

from ..store import ProgConflict, ProgInvalidRecord, ProgNotFound, Store, WriteRefused
from .cards import CardsStore, _optional_epoch, _optional_text, _positive_limit, _required_text, _row, anchor_point

SCHEMA_NAME = "prog.reports"

TRIGGER_KINDS: tuple[str, ...] = ("stop", "wave", "discretion", "request", "desk")
REPORT_STATES: tuple[str, ...] = ("open", "writing", "landed", "archived")
LINK_KINDS: tuple[str, ...] = ("human_page", "also_program", "card_result")

_AP_CHECK = ("substr({column}, 1, 4) = '[ap:' AND substr({column}, -1, 1) = ']' AND length({column}) >= 7")

REPORTS_SCHEMA: tuple = (
    (
        "CREATE TABLE IF NOT EXISTS prog_reports ("
        "report_ap TEXT PRIMARY KEY CHECK(" + _AP_CHECK.format(column="report_ap") + "), "
        "title TEXT NOT NULL CHECK(length(trim(title)) > 0), "
        "home_program TEXT NULL CHECK(home_program IS NULL OR ("
        + _AP_CHECK.format(column="home_program") + ")), "
        "about_ref TEXT, "
        "trigger_kind TEXT NOT NULL CHECK(trigger_kind IN "
        "('stop', 'wave', 'discretion', 'request', 'desk')), "
        "state TEXT NOT NULL CHECK(state IN ('open', 'writing', 'landed', 'archived')), "
        "artifact_path TEXT, "
        "html_sha256 TEXT, "
        "created_at REAL NOT NULL, "
        "landed_at REAL, "
        "landed_by TEXT NULL CHECK(landed_by IS NULL OR length(trim(landed_by)) > 0), "
        "updated_at REAL NULL, "
        "version INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1), "
        "CHECK(landed_at IS NOT NULL OR (landed_by IS NULL AND updated_at IS NULL)), "
        "CHECK(state != 'landed' OR landed_at IS NOT NULL))",

        "CREATE INDEX IF NOT EXISTS prog_reports_program_idx ON prog_reports(home_program, created_at DESC)",

        "CREATE TABLE IF NOT EXISTS prog_report_links ("
        "report_ap TEXT NOT NULL REFERENCES prog_reports(report_ap) ON DELETE CASCADE, "
        "target_ap TEXT NOT NULL CHECK(" + _AP_CHECK.format(column="target_ap") + "), "
        "link_kind TEXT NOT NULL CHECK(link_kind IN ('human_page', 'also_program', 'card_result')), "
        "PRIMARY KEY(report_ap, target_ap, link_kind))",

        "CREATE INDEX IF NOT EXISTS prog_report_links_target_idx ON prog_report_links(target_ap, link_kind)",

        "CREATE TABLE IF NOT EXISTS prog_report_briefs ("
        "report_ap TEXT NOT NULL REFERENCES prog_reports(report_ap) ON DELETE CASCADE, "
        "seq INTEGER NOT NULL CHECK(seq >= 1), "
        "opened_at REAL NOT NULL, "
        "opened_by TEXT, "
        "words_since_at REAL, "
        "brief_text TEXT, "
        "writer_result_text TEXT, "
        "PRIMARY KEY(report_ap, seq))",
    ),
)

_SHA256 = re.compile(r"[0-9a-f]{64}")


def _choice(value: Any, field: str, allowed: Sequence[str]) -> str:
    if not isinstance(value, str) or value not in allowed:
        raise ProgInvalidRecord(f"{field} {value!r} is not one of {', '.join(allowed)}")
    return value


def _optional_choice(value: Any, field: str, allowed: Sequence[str]) -> str | None:
    return None if value is None else _choice(value, field, allowed)


def _link_pairs(links: Sequence[tuple[str, str] | Mapping[str, str]] | None) -> list[tuple[str, str]]:
    """Validate every link pair or exact mapping (``target_ap``, ``link_kind``) before a transaction opens."""
    if links is None:
        return []
    if isinstance(links, (str, bytes, Mapping)):
        raise ProgInvalidRecord("links must be a sequence of link pairs or mappings")
    try:
        entries = iter(links)
    except TypeError:
        raise ProgInvalidRecord("links must be a sequence of link pairs or mappings") from None
    pairs: list[tuple[str, str]] = []
    for item in entries:
        if isinstance(item, Mapping):
            if set(item.keys()) != {"target_ap", "link_kind"}:
                raise ProgInvalidRecord(
                    f"link mapping must carry exactly target_ap and link_kind, not {[repr(key) for key in item]}")
            target, link_kind = item["target_ap"], item["link_kind"]
        elif isinstance(item, (tuple, list)) and len(item) == 2:
            target, link_kind = item
        else:
            raise ProgInvalidRecord(f"link must be a (target_ap, link_kind) pair or mapping, not {item!r}")
        pairs.append((anchor_point(target, "target_ap"), _choice(link_kind, "link_kind", LINK_KINDS)))
    return pairs


def ensure(store: Store) -> int:
    """Apply ``prog.reports``; on a ``Store.reader()`` verify the version and never write."""
    if getattr(store, "read_only", False):
        rows = store.read("SELECT version FROM engine_schema WHERE name = ?", (SCHEMA_NAME,))
        if rows and int(rows[0][0]) >= len(REPORTS_SCHEMA):
            return int(rows[0][0])
        raise WriteRefused(f"{SCHEMA_NAME} is not applied and a read-only store cannot apply it")
    return store.schema(SCHEMA_NAME, REPORTS_SCHEMA)


# @beacon[
#   id=engine-prog@ReportsStore,
#   slice_labels=opc-cards-reports,opc-engine,opc-html-report,
#   kind=ast,
#   comment=Sole CAS SQLite authority for prog_reports, prog_report_links, and prog_report_briefs with one-transaction landing provenance plus gated report, brief, and also-program readers.,
# ]
class ReportsStore:
    """One report, its links, its landing provenance and its briefs on one engine store; the one CAS writer and the
    gated readers."""

    def __init__(self, store: Store, *, clock: Callable[[], float] = time.time):
        self.store = store
        self.clock = clock
        ensure(store)

    def _report(self, tx: Any, report_ap: str) -> dict[str, Any]:
        row = _row(tx.execute("SELECT * FROM prog_reports WHERE report_ap = ?", (report_ap,)).fetchone())
        if row is None:
            raise ProgNotFound(f"no report {report_ap}")
        return row

    # ------------------------------------------------------------------ writers

    def open_report(self, report_ap: str, *, title: str, home_program: str | None = None,
                    about_ref: str | None = None, trigger_kind: str = "stop", state: str = "open",
                    brief_text: str | None = None, opened_by: str | None = None,
                    words_since_at: float | None = None, now: float | None = None,
                    expected_version: int | None = None) -> dict[str, Any]:
        """Create a report and optional first brief, or append a reuse brief while preserving landing provenance."""
        CardsStore.require_migrated(self.store)
        handle = anchor_point(report_ap, "report_ap")
        title = _required_text(title, "title")
        program = None if home_program is None else anchor_point(home_program, "home_program")
        trigger_kind = _choice(trigger_kind, "trigger_kind", TRIGGER_KINDS)
        state = _choice(state, "state", REPORT_STATES)
        reference = _optional_text(about_ref, "about_ref")
        opened = _optional_text(opened_by, "opened_by")
        brief = _optional_text(brief_text, "brief_text")
        since = _optional_epoch(words_since_at, "words_since_at")
        stamp = float(self.clock()) if now is None else _optional_epoch(now, "now")

        with self.store.write("prog") as tx:
            existing = _row(tx.execute("SELECT * FROM prog_reports WHERE report_ap = ?", (handle,)).fetchone())
            if existing is None:
                if expected_version is not None:
                    raise ProgConflict(f"no report {handle} at version {int(expected_version)}")
                tx.execute(
                    "INSERT INTO prog_reports(report_ap, title, home_program, about_ref, trigger_kind, state, "
                    "created_at, version) VALUES (?, ?, ?, ?, ?, ?, ?, 1)",
                    (handle, title, program, reference, trigger_kind, state, stamp),
                )
                version = 1
            else:
                current = int(existing["version"])
                if expected_version is None or int(expected_version) != current:
                    raise ProgConflict(
                        f"report {handle} already exists at version {current}; pass expected_version={current} "
                        "to update it")
                tx.execute(
                    "UPDATE prog_reports SET title = ?, home_program = ?, about_ref = ?, trigger_kind = ?, "
                    "state = ?, version = version + 1 WHERE report_ap = ? AND version = ?",
                    (title, program, reference, trigger_kind, state, handle, current),
                )
                version = current + 1
            if brief is not None or opened is not None or (existing is not None and state == "writing"):
                seq = int(tx.execute(
                    "SELECT COALESCE(MAX(seq), 0) + 1 FROM prog_report_briefs WHERE report_ap = ?",
                    (handle,)).fetchone()[0])
                tx.execute(
                    "INSERT INTO prog_report_briefs(report_ap, seq, opened_at, opened_by, words_since_at, "
                    "brief_text) VALUES (?, ?, ?, ?, ?, ?)",
                    (handle, seq, stamp, opened, since, brief),
                )
            tx.event("prog.report_changed", program=program, subject=handle,
                     body={"report_ap": handle, "state": state, "version": version})
            report = self._report(tx, handle)
        return report

    def add_link(self, report_ap: str, target_ap: str, *, link_kind: str) -> dict[str, Any]:
        """Link one report to one target AP; a repeated link is a no-op, and ``prog.report_changed`` commits."""
        CardsStore.require_migrated(self.store)
        handle = anchor_point(report_ap, "report_ap")
        target = anchor_point(target_ap, "target_ap")
        link_kind = _choice(link_kind, "link_kind", LINK_KINDS)

        with self.store.write("prog") as tx:
            report = self._report(tx, handle)
            cursor = tx.execute(
                "INSERT OR IGNORE INTO prog_report_links(report_ap, target_ap, link_kind) VALUES (?, ?, ?)",
                (handle, target, link_kind),
            )
            tx.event("prog.report_changed", program=report.get("home_program"), subject=handle,
                     body={"report_ap": handle, "target_ap": target, "link_kind": link_kind,
                           "inserted": bool(cursor.rowcount)})
        return {"report_ap": handle, "target_ap": target, "link_kind": link_kind,
                "inserted": bool(cursor.rowcount), "version": int(report["version"])}

    def land_report(self, report_ap: str, *, artifact_path: str, html_sha256: str,
                    landed_by: str | None = None, title: str | None = None,
                    links: Sequence[tuple[str, str] | Mapping[str, str]] | None = None,
                    writer_result_text: str | None = None, now: float | None = None,
                    expected_version: int | None = None) -> dict[str, Any]:
        """Land one report in one CAS transaction: artifact, digest, provenance, optional title/links/writer result and
        one ``prog.report_changed``. The first landing stamps ``landed_at``; a relanding preserves it and stamps
        ``updated_at``."""
        CardsStore.require_migrated(self.store)
        handle = anchor_point(report_ap, "report_ap")
        path = _required_text(artifact_path, "artifact_path")
        digest = _required_text(html_sha256, "html_sha256")
        if not _SHA256.fullmatch(digest):
            raise ProgInvalidRecord(f"html_sha256 must be 64 lowercase hex characters, not {html_sha256!r}")
        new_title = _optional_text(title, "title")
        new_landed_by = _optional_text(landed_by, "landed_by")
        link_pairs = _link_pairs(links)
        writer_text = _optional_text(writer_result_text, "writer_result_text")
        stamp = float(self.clock()) if now is None else _optional_epoch(now, "now")

        with self.store.write("prog") as tx:
            report = self._report(tx, handle)
            current = int(report["version"])
            if expected_version is not None and int(expected_version) != current:
                raise ProgConflict(
                    f"report version conflict for {handle}: expected {int(expected_version)}, found {current}")
            tx.execute(
                "UPDATE prog_reports SET state = 'landed', artifact_path = ?, html_sha256 = ?, "
                "title = COALESCE(?, title), landed_at = COALESCE(landed_at, ?), "
                "updated_at = CASE WHEN landed_at IS NULL THEN NULL ELSE ? END, "
                "landed_by = COALESCE(?, landed_by), version = version + 1 "
                "WHERE report_ap = ? AND version = ?",
                (path, digest, new_title, stamp, stamp, new_landed_by, handle, current),
            )
            for target, link_kind in link_pairs:
                tx.execute(
                    "INSERT OR IGNORE INTO prog_report_links(report_ap, target_ap, link_kind) VALUES (?, ?, ?)",
                    (handle, target, link_kind),
                )
            if writer_text is not None:
                latest = tx.execute(
                    "SELECT MAX(seq) FROM prog_report_briefs WHERE report_ap = ?", (handle,)).fetchone()[0]
                if latest is not None:
                    tx.execute(
                        "UPDATE prog_report_briefs SET writer_result_text = ? WHERE report_ap = ? AND seq = ?",
                        (writer_text, handle, int(latest)),
                    )
            tx.event("prog.report_changed", program=report.get("home_program"), subject=handle,
                     body={"report_ap": handle, "state": "landed", "version": current + 1})
            landed = self._report(tx, handle)
        return landed

    # ------------------------------------------------------------------ readers

    @staticmethod
    def get_briefs(store: Store, report_ap: str) -> list[dict[str, Any]]:
        """Every brief of one report, oldest first; zero writes."""
        CardsStore.require_migrated(store)
        handle = anchor_point(report_ap, "report_ap")
        rows = store.read(
            "SELECT * FROM prog_report_briefs WHERE report_ap = ? ORDER BY seq ASC", (handle,))
        return [row for row in (_row(row) for row in rows) if row is not None]

    @staticmethod
    def get_report(store: Store, report_ap: str, *, include_briefs: bool = True) -> dict[str, Any] | None:
        """One report row with its links and, by default, its briefs (three fixed indexed queries); zero writes."""
        CardsStore.require_migrated(store)
        handle = anchor_point(report_ap, "report_ap")
        rows = store.read("SELECT * FROM prog_reports WHERE report_ap = ?", (handle,))
        if not rows:
            return None
        report = _row(rows[0])
        assert report is not None
        report["links"] = [
            {"target_ap": row["target_ap"], "link_kind": row["link_kind"]}
            for row in store.read(
                "SELECT target_ap, link_kind FROM prog_report_links WHERE report_ap = ? "
                "ORDER BY link_kind ASC, target_ap ASC", (handle,))
        ]
        if include_briefs:
            report["briefs"] = [
                row for row in (_row(row) for row in store.read(
                    "SELECT * FROM prog_report_briefs WHERE report_ap = ? ORDER BY seq ASC", (handle,)))
                if row is not None]
        return report

    @staticmethod
    def list_reports(store: Store, *, home_program: str | None = None, include_also: bool = False,
                     state: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        """Reports, newest creation first; ``include_also`` also matches ``also_program`` links; zero writes."""
        CardsStore.require_migrated(store)
        count = _positive_limit(limit)
        where: list[str] = []
        args: list[Any] = []
        if home_program is not None:
            home = anchor_point(home_program, "home_program")
            if include_also:
                where.append(
                    "(home_program = ? OR EXISTS (SELECT 1 FROM prog_report_links l "
                    "WHERE l.report_ap = prog_reports.report_ap AND l.target_ap = ? "
                    "AND l.link_kind = 'also_program'))")
                args.extend((home, home))
            else:
                where.append("home_program = ?")
                args.append(home)
        if state is not None:
            where.append("state = ?")
            args.append(_choice(state, "state", REPORT_STATES))
        clause = (" WHERE " + " AND ".join(where)) if where else ""
        rows = store.read(
            "SELECT * FROM prog_reports" + clause + " ORDER BY created_at DESC, report_ap ASC LIMIT ?",
            (*args, count),
        )
        return [row for row in (_row(row) for row in rows) if row is not None]

    @staticmethod
    def render_report_head(report: dict[str, Any], links: Sequence[dict[str, Any]] = ()) -> str:
        """One report's deterministic one-way head: identity, state, artifact and links."""
        lines = [f"📄 Report · {report.get('report_ap')} · {report.get('title')}"]
        state = str(report.get("state") or "")
        home = f" · {report['home_program']}" if report.get("home_program") else ""
        lines.append(f"State: {state}{home}")
        if report.get("artifact_path"):
            digest = report.get("html_sha256") or ""
            lines.append(f"Artifact: {report['artifact_path']}" + (f" · sha256 {digest[:12]}…" if digest else ""))
        for link in links:
            lines.append(f"Link: {link.get('link_kind')} → {link.get('target_ap')}")
        return "\n".join(lines) + "\n"
