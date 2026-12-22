"""HTML reports, their links and their briefs (Tail Packet 3 §3.2): ``prog.reports``.

What a caller learns:

- ``ReportsStore(store)`` is the one writer of ``prog_reports``, ``prog_report_links`` and ``prog_report_briefs``;
  it applies ``prog.reports`` on a writable store and never touches the cards, rows or W4-D bookkeeping tables.
- Every mutation checks I-3's caller inside its own literal ``"prog"`` transaction.
- Compare-and-set ``version`` conflicts roll back the act, with no Workflowy call inside the transaction.
- ``land_report`` records landing provenance in that same transaction: the first landing stamps an immutable
  ``landed_at`` (``updated_at`` stays null), a relanding preserves ``landed_at`` and stamps ``updated_at``; an optional
  ``landed_by``, ``title``, ``links`` and the latest brief's ``writer_result_text`` commit atomically with it.
- ``get_briefs``, ``get_report`` and ``list_reports`` are the read-only readers (brief order, report links,
  optional ``also_program`` membership); none of them scans Workflowy.
- ``render_report_head`` is the deterministic one-way head of one report and its links, never a reader of Workflowy.
"""
from __future__ import annotations

import re
import time
from collections.abc import Mapping
from pathlib import PurePosixPath
from typing import Any, Callable, Sequence

from ..store import ProgConflict, ProgInvalidRecord, ProgNotFound, Store, WriteRefused
from ..state.sessions import check_caller
from .cards import _optional_epoch, _optional_text, _positive_limit, _required_text, _row, anchor_point

SCHEMA_NAME = "prog.reports"
_UNSET: Any = object()

TRACKED_REPORT_KINDS: tuple[str, ...] = ("program", "standalone")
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
    (
        "ALTER TABLE prog_reports ADD COLUMN report_kind TEXT NULL "
        "CHECK (report_kind IS NULL "
        "OR (report_kind = 'program' AND home_program IS NOT NULL) "
        "OR (report_kind = 'standalone' AND home_program IS NULL))",
        "ALTER TABLE prog_reports ADD COLUMN repository TEXT NULL "
        "CHECK (repository IS NULL OR (length(trim(repository)) > 0 AND repository = trim(repository)))",
        "ALTER TABLE prog_reports ADD COLUMN socket_ap TEXT NULL "
        "CHECK (socket_ap IS NULL OR (" + _AP_CHECK.format(column="socket_ap") + "))",
        "ALTER TABLE prog_reports ADD COLUMN session_id TEXT NULL "
        "CHECK (session_id IS NULL OR length(trim(session_id)) > 0)",
        "CREATE INDEX IF NOT EXISTS prog_reports_kind_idx "
        "ON prog_reports(report_kind, created_at DESC) WHERE report_kind IS NOT NULL",
    ),
)

MIN_WRITER_VERSION = 2
MIN_READER_VERSION = 1

_SHA256 = re.compile(r"[0-9a-f]{64}")


def _relative_posix_path(value: Any, field: str = "artifact_path") -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise ProgInvalidRecord(f"{field} must be a non-empty trimmed relative POSIX path, got {value!r}")
    if "\\" in value or "\x00" in value or value.startswith("/") or value.endswith("/"):
        raise ProgInvalidRecord(f"{field} must be a normalized relative POSIX path, got {value!r}")
    parts = value.split("/")
    if len(parts) < 2 or any(not p or p in (".", "..") for p in parts):
        raise ProgInvalidRecord(f"{field} must have at least 2 safe POSIX segments, got {value!r}")
    if len(PurePosixPath(value).parts) < 2:
        raise ProgInvalidRecord(f"{field} must sit inside a report folder, got {value!r}")
    return value


def _required_token(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip() or any(ch.isspace() for ch in value):
        raise ProgInvalidRecord(f"{field} must be a non-empty token without whitespace, got {value!r}")
    return value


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
    """Apply ``prog.reports`` (step 2, floors 2/1); on a ``Store.reader()`` verify the version and never write."""
    if getattr(store, "read_only", False):
        rows = store.read("SELECT version FROM engine_schema WHERE name = ?", (SCHEMA_NAME,))
        if rows and int(rows[0][0]) >= len(REPORTS_SCHEMA):
            return int(rows[0][0])
        raise WriteRefused(f"{SCHEMA_NAME} is not applied and a read-only store cannot apply it")
    return store.schema(
        SCHEMA_NAME,
        REPORTS_SCHEMA,
        min_writer_version=MIN_WRITER_VERSION,
        min_reader_version=MIN_READER_VERSION,
    )


# @beacon[
#   id=engine-prog@ReportsStore,
#   slice_labels=opc-cards-reports,opc-engine,opc-html-report,
#   kind=ast,
#   comment=Own prog_reports (v2: report_kind, repository, socket_ap, session_id; NULL on history), links, and brief history with I-3 check_caller inside each prog transaction; INSERT requires report_kind/repository/artifact_path and records session_id+socket_ap from check_caller; reuse and land enforce owner-level immutability (ProgConflict on disagreement, COALESCE stamping historical NULL artifact_path once).,
# ]
class ReportsStore:
    """One retained report authority with caller-checked mutations and SQL-only readers."""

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

    def open_report(self, report_ap: str, *, caller: str, title: str, home_program: Any = _UNSET,
                    about_ref: str | None = None, trigger_kind: str = "stop", state: str = "open",
                    report_kind: str | None = None, repository: str | None = None,
                    artifact_path: str | None = None, brief_text: str | None = None,
                    opened_by: str | None = None, words_since_at: float | None = None,
                    now: float | None = None, expected_version: int | None = None) -> dict[str, Any]:
        """Create a report and optional first brief, or append a reuse brief while enforcing immutability."""
        handle = anchor_point(report_ap, "report_ap")
        title = _required_text(title, "title")
        home_supplied = home_program is not _UNSET
        program = None if (not home_supplied or home_program is None) else anchor_point(home_program, "home_program")
        trigger_kind = _choice(trigger_kind, "trigger_kind", TRIGGER_KINDS)
        state = _choice(state, "state", REPORT_STATES)
        kind_val = None if report_kind is None else _choice(report_kind, "report_kind", TRACKED_REPORT_KINDS)
        repo_val = None if repository is None else _required_token(repository, "repository")
        path_val = None if artifact_path is None else _relative_posix_path(artifact_path, "artifact_path")
        reference = _optional_text(about_ref, "about_ref")
        opened = _required_text(caller, "caller")
        brief = _optional_text(brief_text, "brief_text")
        since = _optional_epoch(words_since_at, "words_since_at")
        stamp = float(self.clock()) if now is None else _optional_epoch(now, "now")

        with self.store.write("prog") as tx:
            caller_row = check_caller(tx, caller)
            caller_session_id = _required_text(caller_row["id"], "session_id")
            raw_socket = caller_row["socket"] if "socket" in caller_row.keys() else None
            caller_socket_ap = anchor_point(raw_socket, "socket_ap") if raw_socket is not None else None

            existing = _row(tx.execute("SELECT * FROM prog_reports WHERE report_ap = ?", (handle,)).fetchone())
            if existing is None:
                if expected_version is not None:
                    raise ProgConflict(f"no report {handle} at version {int(expected_version)}")
                if kind_val is None:
                    raise ProgInvalidRecord(f"report_kind is required for new report {handle}")
                if kind_val == "program" and program is None:
                    raise ProgInvalidRecord(f"report_kind 'program' requires home_program for {handle}")
                if kind_val == "standalone" and program is not None:
                    raise ProgInvalidRecord(f"report_kind 'standalone' forbids home_program for {handle}")
                if repo_val is None:
                    raise ProgInvalidRecord(f"repository is required for new report {handle}")
                if path_val is None:
                    raise ProgInvalidRecord(f"artifact_path is required for new report {handle}")
                tx.execute(
                    "INSERT INTO prog_reports(report_ap, title, home_program, about_ref, trigger_kind, state, "
                    "artifact_path, created_at, version, report_kind, repository, socket_ap, session_id) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?)",
                    (handle, title, program, reference, trigger_kind, state, path_val, stamp,
                     kind_val, repo_val, caller_socket_ap, caller_session_id),
                )
            else:
                current = int(existing["version"])
                if expected_version is None or int(expected_version) != current:
                    raise ProgConflict(
                        f"report {handle} already exists at version {current}; pass expected_version={current} "
                        "to update it")
                existing_kind = existing["report_kind"]
                existing_repo = existing["repository"]
                existing_path = existing["artifact_path"]
                existing_home = existing["home_program"]

                if home_supplied and program != existing_home:
                    raise ProgConflict(
                        f"home_program_immutable: {handle} belongs to {existing_home!r}, not {program!r}"
                    )
                if existing_kind is None:
                    if kind_val is not None:
                        raise ProgConflict(
                            f"report_kind_immutable: historical report {handle} has NULL report_kind (zero backfill)"
                        )
                elif kind_val is not None and kind_val != existing_kind:
                    raise ProgConflict(
                        f"report_kind_immutable: {handle} has report_kind={existing_kind!r}, not {kind_val!r}"
                    )
                if existing_repo is None:
                    if repo_val is not None and repo_val != "nexus-data":
                        raise ProgConflict(
                            f"repository_immutable: historical report {handle} belongs to nexus-data, not {repo_val!r}"
                        )
                elif repo_val is not None and repo_val != existing_repo:
                    raise ProgConflict(
                        f"repository_immutable: {handle} belongs to {existing_repo!r}, not {repo_val!r}"
                    )
                if existing_path is None:
                    if path_val is not None:
                        raise ProgConflict(
                            f"artifact_path_immutable: historical open report {handle} has NULL artifact_path"
                        )
                elif path_val is not None and path_val != existing_path:
                    raise ProgConflict(
                        f"artifact_path_immutable: {handle} is at {existing_path!r}, not {path_val!r}"
                    )

                tx.execute(
                    "UPDATE prog_reports SET title = ?, about_ref = ?, trigger_kind = ?, "
                    "state = ?, version = version + 1 WHERE report_ap = ? AND version = ?",
                    (title, reference, trigger_kind, state, handle, current),
                )
            if brief is not None or opened is not None or (existing is not None and state == "writing"):
                seq = int(tx.execute(
                    "SELECT COALESCE(MAX(seq), 0) + 1 FROM prog_report_briefs WHERE report_ap = ?",
                    (handle,)).fetchone()[0])
                tx.execute(
                    "INSERT INTO prog_report_briefs(report_ap, seq, opened_at, opened_by, words_since_at, "
                    "brief_text) VALUES (?, ?, ?, ?, ?, ?)",
                    (handle, seq, stamp, opened, since, brief),
                )
            report = self._report(tx, handle)
        return report

    def add_link(self, report_ap: str, target_ap: str, *, caller: str, link_kind: str) -> dict[str, Any]:
        """Check the caller and link a report to a target; a repeated link is a no-op."""
        handle = anchor_point(report_ap, "report_ap")
        target = anchor_point(target_ap, "target_ap")
        link_kind = _choice(link_kind, "link_kind", LINK_KINDS)

        with self.store.write("prog") as tx:
            check_caller(tx, caller)
            report = self._report(tx, handle)
            cursor = tx.execute(
                "INSERT OR IGNORE INTO prog_report_links(report_ap, target_ap, link_kind) VALUES (?, ?, ?)",
                (handle, target, link_kind),
            )
        return {"report_ap": handle, "target_ap": target, "link_kind": link_kind,
                "inserted": bool(cursor.rowcount), "version": int(report["version"])}

    def land_report(self, report_ap: str, *, caller: str, artifact_path: str | None = None,
                    html_sha256: str, landed_by: str | None = None, title: str | None = None,
                    links: Sequence[tuple[str, str] | Mapping[str, str]] | None = None,
                    writer_result_text: str | None = None, now: float | None = None,
                    expected_version: int | None = None) -> dict[str, Any]:
        """Land one report in one caller-checked CAS transaction with owner-enforced artifact_path immutability.
        The first landing stamps ``landed_at``; a relanding preserves it and stamps ``updated_at``."""
        handle = anchor_point(report_ap, "report_ap")
        path = None if artifact_path is None else _relative_posix_path(artifact_path, "artifact_path")
        digest = _required_text(html_sha256, "html_sha256")
        if not _SHA256.fullmatch(digest):
            raise ProgInvalidRecord(f"html_sha256 must be 64 lowercase hex characters, not {html_sha256!r}")
        new_title = _optional_text(title, "title")
        new_landed_by = _required_text(caller, "caller")
        link_pairs = _link_pairs(links)
        writer_text = _optional_text(writer_result_text, "writer_result_text")
        stamp = float(self.clock()) if now is None else _optional_epoch(now, "now")

        with self.store.write("prog") as tx:
            check_caller(tx, caller)
            report = self._report(tx, handle)
            current = int(report["version"])
            if expected_version is not None and int(expected_version) != current:
                raise ProgConflict(
                    f"report version conflict for {handle}: expected {int(expected_version)}, found {current}")
            existing_path = report["artifact_path"]
            if existing_path is None:
                if path is None:
                    raise ProgInvalidRecord(
                        f"artifact_path is required to land historical report {handle} with NULL artifact_path"
                    )
            elif path is not None and path != existing_path:
                raise ProgConflict(
                    f"artifact_path_immutable: {handle} is recorded at {existing_path!r}, not {path!r}"
                )
            tx.execute(
                "UPDATE prog_reports SET state = 'landed', artifact_path = COALESCE(artifact_path, ?), "
                "html_sha256 = ?, title = COALESCE(?, title), landed_at = COALESCE(landed_at, ?), "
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
            landed = self._report(tx, handle)
        return landed

    # ------------------------------------------------------------------ readers

    @staticmethod
    def get_briefs(store: Store, report_ap: str) -> list[dict[str, Any]]:
        """Every brief of one report, oldest first; zero writes."""
        handle = anchor_point(report_ap, "report_ap")
        rows = store.read(
            "SELECT * FROM prog_report_briefs WHERE report_ap = ? ORDER BY seq ASC", (handle,))
        return [row for row in (_row(row) for row in rows) if row is not None]

    @staticmethod
    def get_report(store: Store, report_ap: str, *, include_briefs: bool = True) -> dict[str, Any] | None:
        """One report row with its links and, by default, its briefs (three fixed indexed queries); zero writes."""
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
        home = f" · {report['home_program']}" if report.get("home_program") else " · no home program"
        lines.append(f"State: {state}{home}")
        if report.get("artifact_path"):
            digest = report.get("html_sha256") or ""
            lines.append(f"Artifact: {report['artifact_path']}" + (f" · sha256 {digest[:12]}…" if digest else ""))
        for link in links:
            lines.append(f"Link: {link.get('link_kind')} → {link.get('target_ap')}")
        return "\n".join(lines) + "\n"
