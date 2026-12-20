"""Sole durable SQLite authority for level-four claims and claim-writer runs (§3.3).

``claims.sqlite3`` is the sole authority for claims and claim-writer runs. The
topic Markdown is a strictly one-way S10 render of these rows.

Every durable row change bumps ``mem_claims_meta.seq`` and stamps the row's
``updated_seq``, so an incremental reader (``changed_since``) can replay the
database without consulting Git. ``store_id`` identifies one database instance:
a restored copy is reconciled in full, never by a monotone sequence guess.
"""
from __future__ import annotations

import contextlib
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import sys
import time
from typing import Any
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from anchor_ids import parse_handle
from memory import vocab
from memory import ids as memory_ids

SCHEMA_VERSION = 2
DB_MODE = 0o600
BUSY_TIMEOUT_MS = 15000
RESTORE_MARKER_NAME = "claims-restore-marker.json"
DAY_MS = 86_400_000
CLAIM_RUN_STATES = frozenset({"starting", "running", "finished", "failed", "timed_out"})


class RunNotRunningError(ValueError):
    """Raised when a write or finish targets a claim-writer run whose state is not 'running'."""


_DDL = (
    """CREATE TABLE IF NOT EXISTS mem_claims_meta(
  id INTEGER PRIMARY KEY CHECK(id = 1),
  schema_version INTEGER NOT NULL CHECK(schema_version = 2),
  store_id TEXT NOT NULL,
  seq INTEGER NOT NULL DEFAULT 0 CHECK(seq >= 0),
  imported_from_git_sha TEXT,
  imported_at_ms INTEGER
)""",
    """CREATE TABLE IF NOT EXISTS mem_claim_topics(
  slug TEXT PRIMARY KEY CHECK(length(slug) > 0),
  title TEXT NOT NULL CHECK(length(title) > 0),
  updated_at_ms INTEGER NOT NULL
)""",
    """CREATE TABLE IF NOT EXISTS mem_claims(
  claim_id TEXT PRIMARY KEY,
  topic_slug TEXT NOT NULL REFERENCES mem_claim_topics(slug) ON DELETE RESTRICT,
  heading TEXT NOT NULL CHECK(length(heading) > 0),
  body TEXT NOT NULL CHECK(length(body) > 0),
  kind TEXT NOT NULL CHECK(kind IN ('decision','priority','rule','plan','circumstance','idea')),
  scope TEXT NOT NULL CHECK(scope IN ('one-off','time-bounded','standing')),
  state TEXT NOT NULL CHECK(state IN ('active','superseded','revoked')),
  said_at TEXT NOT NULL,
  holds_until TEXT,
  last_confirmed_at TEXT,
  revoked_at TEXT,
  revoked_reason TEXT,
  unverified INTEGER NOT NULL DEFAULT 0 CHECK(unverified IN (0, 1)),
  version INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1),
  updated_seq INTEGER NOT NULL CHECK(updated_seq >= 1),
  created_at_ms INTEGER NOT NULL,
  updated_at_ms INTEGER NOT NULL,
  CHECK((state = 'revoked') = (revoked_at IS NOT NULL))
)""",
    "CREATE INDEX IF NOT EXISTS mem_claims_topic_state ON mem_claims(topic_slug, state)",
    "CREATE INDEX IF NOT EXISTS mem_claims_seq ON mem_claims(updated_seq)",
    """CREATE TABLE IF NOT EXISTS mem_claim_quotes(
  claim_id TEXT NOT NULL REFERENCES mem_claims(claim_id) ON DELETE CASCADE,
  ord INTEGER NOT NULL CHECK(ord >= 0),
  ref TEXT NOT NULL CHECK(length(ref) > 0),
  quote_text TEXT NOT NULL CHECK(length(quote_text) > 0),
  PRIMARY KEY(claim_id, ord)
)""",
    """CREATE TABLE IF NOT EXISTS mem_claim_programs(
  claim_id TEXT NOT NULL REFERENCES mem_claims(claim_id) ON DELETE CASCADE,
  program_ap TEXT NOT NULL,
  PRIMARY KEY(claim_id, program_ap)
)""",
    "CREATE INDEX IF NOT EXISTS mem_claim_programs_ap ON mem_claim_programs(program_ap)",
    """CREATE TABLE IF NOT EXISTS mem_claim_supersedes(
  claim_id TEXT NOT NULL REFERENCES mem_claims(claim_id) ON DELETE CASCADE,
  superseded_claim_id TEXT NOT NULL REFERENCES mem_claims(claim_id) ON DELETE RESTRICT,
  PRIMARY KEY(claim_id, superseded_claim_id),
  CHECK(claim_id <> superseded_claim_id)
)""",
    """CREATE TABLE IF NOT EXISTS mem_claim_runs(
  run_id TEXT PRIMARY KEY,
  state TEXT NOT NULL CHECK(state IN ('starting','running','finished','failed','timed_out')),
  started_at_ms INTEGER NOT NULL,
  finished_at_ms INTEGER,
  session_id TEXT,
  seat TEXT,
  summary_json TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(summary_json)),
  error TEXT
)""",
    "CREATE INDEX IF NOT EXISTS mem_claim_runs_state_started ON mem_claim_runs(state, started_at_ms)",
    """CREATE TABLE IF NOT EXISTS mem_claim_run_days(
  run_id TEXT NOT NULL REFERENCES mem_claim_runs(run_id) ON DELETE CASCADE,
  day TEXT NOT NULL CHECK(length(day) = 10),
  turn_count INTEGER NOT NULL DEFAULT 0 CHECK(turn_count >= 0),
  digest_sha TEXT,
  PRIMARY KEY(run_id, day)
)""",
    "CREATE INDEX IF NOT EXISTS mem_claim_run_days_day ON mem_claim_run_days(day)",
    """CREATE TABLE IF NOT EXISTS mem_s10_applied_requests(
  request_id TEXT PRIMARY KEY,
  action TEXT NOT NULL CHECK(action IN ('render_topics','render_horizon','import_sync')),
  target_slug TEXT,
  git_sha TEXT,
  applied_at_ms INTEGER NOT NULL
)""",
)

_S10_ACTIONS = frozenset({"render_topics", "render_horizon", "import_sync"})
_RUN_SUMMARY_EXCLUDED = frozenset(
    {"run", "state", "started_at", "finished_at", "session", "seat", "error"})


def _now_ms() -> int:
    return int(time.time() * 1000)


def _utc_iso() -> str:
    """One ISO-8601 UTC second, the stamp the restore marker records when consumed."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# @beacon[
#   id=opc-memory@ClaimsStore,
#   slice_labels=opc-memory,opc-stores,
#   kind=ast,
#   comment=Sole durable SQLite authority (claims.sqlite3, schema v2, 0600, WAL, synchronous=FULL, FK=ON) for L4 claims, quotes, program links, supersedes, CW runs (including timed_out and indexed state/started_at queries, CAS running/finish transitions, and U9H-3 retention prune_runs), one-way S10 render ledger, restore-marker store_id rotation, and incremental changed_since reader.,
# ]
class ClaimsStore:
    """One ``claims.sqlite3``: schema v2, claim and run CRUD, bounded run queries, and U9H-3 retention."""

    def __init__(self, path: Path | str):
        self.path = Path(path).expanduser()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(self.path), timeout=15.0, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        os.chmod(self.path, DB_MODE)
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
        self._init_schema()

    # ------------------------------------------------------------------ lifecycle

    @classmethod
    def from_config(cls, cfg: Mapping[str, Any]) -> "ClaimsStore":
        """Open the configured database, expanding ``~`` ourselves (memory.config does not)."""
        raw = cfg.get("claims_db_path") or (
            Path(cfg["state_dir"]).expanduser() / "claims.sqlite3")
        return cls(raw)

    def _init_schema(self) -> None:
        restored = self._unconsumed_restore_marker()
        version = self.db.execute("PRAGMA user_version").fetchone()[0]
        page_count = self.db.execute("PRAGMA page_count").fetchone()[0]
        if version == 0 and page_count == 0:
            self.db.execute("PRAGMA auto_vacuum=INCREMENTAL")
            self.db.execute("PRAGMA journal_mode=WAL")
            with self._write():
                for statement in _DDL:
                    self.db.execute(statement)
                self.db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
                self.db.execute(
                    "INSERT OR IGNORE INTO mem_claims_meta(id, schema_version, store_id, seq) "
                    "VALUES(1, ?, ?, 0)", (SCHEMA_VERSION, uuid.uuid4().hex))
        elif version == 1:
            self.db.execute("PRAGMA journal_mode=WAL")
            self._upgrade_v1_to_v2()
        elif version != SCHEMA_VERSION:
            self.db.close()
            raise RuntimeError(
                f"claims_schema_mismatch: {self.path} has PRAGMA user_version={version}; expected {SCHEMA_VERSION}")
        else:
            self.db.execute("PRAGMA journal_mode=WAL")
        if restored is not None:
            with self._write():
                # The marker names a database vault just linked in place: a fresh identity
                # makes every reader reconcile in full instead of trusting a sequence the
                # restored copy may already have reached.
                self.db.execute(
                    "UPDATE mem_claims_meta SET store_id=? WHERE id=1", (uuid.uuid4().hex,))
            self._consume_restore_marker(restored)

    def _upgrade_v1_to_v2(self) -> None:
        """One-time atomic upgrade from schema v1 to v2 (widened mem_claim_runs CHECK + state index)."""
        self.db.execute("PRAGMA foreign_keys=OFF")
        try:
            with self._write():
                self.db.execute(
                    """CREATE TABLE mem_claims_meta_v2(
                      id INTEGER PRIMARY KEY CHECK(id = 1),
                      schema_version INTEGER NOT NULL CHECK(schema_version = 2),
                      store_id TEXT NOT NULL,
                      seq INTEGER NOT NULL DEFAULT 0 CHECK(seq >= 0),
                      imported_from_git_sha TEXT,
                      imported_at_ms INTEGER
                    )""")
                self.db.execute(
                    """INSERT INTO mem_claims_meta_v2(id, schema_version, store_id, seq,
                                                      imported_from_git_sha, imported_at_ms)
                       SELECT id, 2, store_id, seq, imported_from_git_sha, imported_at_ms
                       FROM mem_claims_meta""")
                self.db.execute("DROP TABLE mem_claims_meta")
                self.db.execute("ALTER TABLE mem_claims_meta_v2 RENAME TO mem_claims_meta")

                self.db.execute(
                    """CREATE TABLE mem_claim_runs_v2(
                      run_id TEXT PRIMARY KEY,
                      state TEXT NOT NULL CHECK(state IN ('starting','running','finished','failed','timed_out')),
                      started_at_ms INTEGER NOT NULL,
                      finished_at_ms INTEGER,
                      session_id TEXT,
                      seat TEXT,
                      summary_json TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(summary_json)),
                      error TEXT
                    )""")
                self.db.execute(
                    """INSERT INTO mem_claim_runs_v2(run_id, state, started_at_ms, finished_at_ms,
                                                     session_id, seat, summary_json, error)
                       SELECT run_id, state, started_at_ms, finished_at_ms,
                              session_id, seat, summary_json, error
                       FROM mem_claim_runs""")
                self.db.execute("DROP TABLE mem_claim_runs")
                self.db.execute("ALTER TABLE mem_claim_runs_v2 RENAME TO mem_claim_runs")
                self.db.execute(
                    "CREATE INDEX IF NOT EXISTS mem_claim_runs_state_started "
                    "ON mem_claim_runs(state, started_at_ms)")
                self.db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        finally:
            self.db.execute("PRAGMA foreign_keys=ON")
        broken = self.db.execute("PRAGMA foreign_key_check").fetchall()
        if broken:
            raise RuntimeError(f"claims v1->v2 upgrade foreign key check failed: {len(broken)} violation(s)")

    def _restore_marker_path(self) -> Path:
        """The restore marker vault writes beside the database before it links a copy in."""
        return self.path.parent / RESTORE_MARKER_NAME

    def _unconsumed_restore_marker(self) -> dict | None:
        """The marker payload while its ``consumed_at`` is still null, else ``None``."""
        path = self._restore_marker_path()
        if not path.exists():
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}  # An unreadable marker still names one restore: rotate, then rewrite it.
        if not isinstance(payload, dict):
            return {}
        return None if payload.get("consumed_at") is not None else payload

    def _consume_restore_marker(self, payload: dict) -> None:
        """Set ``consumed_at`` atomically (0600) so later opens never rotate this database again."""
        path = self._restore_marker_path()
        data = json.dumps({**payload, "consumed_at": _utc_iso()},
                          indent=1, sort_keys=False) + "\n"
        part = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.part")
        descriptor = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_CLOEXEC, DB_MODE)
        try:
            os.write(descriptor, data.encode("utf-8"))
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        os.chmod(part, DB_MODE)
        os.replace(part, path)

    @contextlib.contextmanager
    def _write(self):
        """One explicit write transaction; any failure rolls every row and sequence back."""
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            with contextlib.suppress(sqlite3.Error):
                self.db.execute("ROLLBACK")
            raise
        else:
            self.db.execute("COMMIT")

    def close(self) -> None:
        self.db.close()

    def __enter__(self) -> "ClaimsStore":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def meta(self) -> dict:
        return dict(self.db.execute("SELECT * FROM mem_claims_meta WHERE id=1").fetchone())

    def _bump_seq(self) -> int:
        row = self.db.execute("SELECT seq FROM mem_claims_meta WHERE id=1").fetchone()
        seq = int(row["seq"]) + 1
        self.db.execute("UPDATE mem_claims_meta SET seq=? WHERE id=1", (seq,))
        return seq

    # ------------------------------------------------------------------ claims

    def next_claim_id(self, day: str) -> str:
        """The next unused CLM-<day>-NNN counter for one day, from the database only."""
        prefix = f"CLM-{day}-"
        highest = 0
        for (claim_id,) in self.db.execute(
                "SELECT claim_id FROM mem_claims WHERE claim_id LIKE ?", (prefix + "%",)):
            try:
                parsed = memory_ids.parse_id(claim_id, expected_kind="CLM")
            except ValueError:
                continue
            if parsed.day == day:
                highest = max(highest, parsed.seq_int)
        return memory_ids.format_id("CLM", day, highest + 1)

    def add_claims(self, entries: list[dict], *, day: str, now_ms: int) -> dict:
        """Insert verified claims, their links and supersessions in one durable transaction."""
        accepted: list[str] = []
        refused: list[dict] = []
        superseded: list[str] = []
        changed: set[str] = set()
        with self._write():
            topic_rows = {row["slug"]: dict(row) for row in
                          self.db.execute("SELECT * FROM mem_claim_topics")}
            claim_rows = {row["claim_id"]: dict(row) for row in
                          self.db.execute("SELECT claim_id, state, topic_slug FROM mem_claims")}
            counter = self._max_counter(day)
            for entry in entries:
                claim = entry["claim"]
                slug = claim.get("topic")
                item = entry.get("item")
                try:
                    if not isinstance(slug, str) or not slug:
                        raise ValueError("claim needs a topic slug")
                    if slug not in topic_rows and not (entry.get("topic_title")
                                                       and entry.get("topic_header")):
                        raise ValueError(
                            "quotation draft for a new topic needs topic_title and topic_header")
                    for ident in claim.get("supersedes") or []:
                        if ident not in claim_rows or claim_rows[ident]["state"] != "active":
                            raise ValueError(
                                f"quotation draft supersedes a missing or non-active claim: {ident}")
                    revoked = claim.get("revoked")
                    revoked_at = (revoked.get("at") if isinstance(revoked, dict) else None) \
                        or claim.get("revoked_at")
                    state = claim.get("state") or "active"
                    if state == "revoked" and not revoked_at:
                        raise ValueError("a revoked claim needs revoked_at")
                    body = str(claim.get("body") or "").strip()
                    if not body:
                        body = "\n\n".join(str(quote.get("text") or "")
                                           for quote in claim.get("quotes") or []) \
                            or str(claim.get("heading") or "").strip()
                    if not body:
                        raise ValueError("claim needs a body, a quotation or a heading")
                except ValueError as error:
                    reason = str(error)
                    if "quotation" not in reason.lower():
                        reason = "quotation draft refused: " + reason
                    refused.append({"item": item, "heading": claim.get("heading"), "reason": reason})
                    continue
                counter += 1
                claim_id = memory_ids.format_id("CLM", day, counter)
                seq = self._bump_seq()
                title = str(entry.get("topic_title") or topic_rows.get(slug, {}).get("title")
                            or slug).strip()
                self.db.execute(
                    "INSERT INTO mem_claim_topics(slug, title, updated_at_ms) VALUES(?,?,?) "
                    "ON CONFLICT(slug) DO UPDATE SET title=excluded.title, "
                    "updated_at_ms=excluded.updated_at_ms", (slug, title, now_ms))
                topic_rows[slug] = {"slug": slug, "title": title, "updated_at_ms": now_ms}
                self.db.execute(
                    "INSERT INTO mem_claims(claim_id, topic_slug, heading, body, kind, scope, "
                    "state, said_at, holds_until, last_confirmed_at, revoked_at, revoked_reason, "
                    "unverified, version, updated_seq, created_at_ms, updated_at_ms) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (claim_id, slug, str(claim["heading"]).strip(), body,
                     claim["kind"], claim["scope"], state, claim["said_at"],
                     claim.get("holds_until"), claim.get("last_confirmed_at")
                     or claim.get("confirmed_at"), revoked_at if state == "revoked" else None,
                     ((revoked.get("reason") if isinstance(revoked, dict) else None)
                      or claim.get("revoked_reason")) if state == "revoked" else None,
                     int(bool(claim.get("unverified"))), 1, seq, now_ms, now_ms))
                for order, quote in enumerate(claim.get("quotes") or []):
                    self.db.execute(
                        "INSERT INTO mem_claim_quotes(claim_id, ord, ref, quote_text) "
                        "VALUES(?,?,?,?)", (claim_id, order, quote["ref"], quote["text"]))
                for program in claim.get("programs") or []:
                    handle = parse_handle(program)
                    if handle.kind != "ap":
                        raise ValueError(f"program must be an [ap:CORE] handle: {program!r}")
                    self.db.execute(
                        "INSERT INTO mem_claim_programs(claim_id, program_ap) VALUES(?,?)",
                        (claim_id, handle.canonical))
                for ident in claim.get("supersedes") or []:
                    self.db.execute(
                        "INSERT INTO mem_claim_supersedes(claim_id, superseded_claim_id) "
                        "VALUES(?,?)", (claim_id, ident))
                    change_seq = self._bump_seq()
                    self.db.execute(
                        "UPDATE mem_claims SET state='superseded', version=version+1, "
                        "updated_seq=?, updated_at_ms=? WHERE claim_id=?",
                        (change_seq, now_ms, ident))
                    claim_rows[ident] = {**claim_rows[ident], "state": "superseded"}
                    changed.add(claim_rows[ident]["topic_slug"])
                    superseded.append(ident)
                accepted.append(claim_id)
                changed.add(slug)
        return {"accepted": [self.get_claim(claim_id) for claim_id in accepted],
                "refused": refused, "superseded": superseded,
                "changed_slugs": sorted(changed)}

    def _max_counter(self, day: str) -> int:
        prefix = f"CLM-{day}-"
        highest = 0
        for (claim_id,) in self.db.execute(
                "SELECT claim_id FROM mem_claims WHERE claim_id LIKE ?", (prefix + "%",)):
            try:
                parsed = memory_ids.parse_id(claim_id, expected_kind="CLM")
            except ValueError:
                continue
            if parsed.day == day:
                highest = max(highest, parsed.seq_int)
        return highest

    def confirm_claim(self, claim_id: str, *, confirmed_at: str, now_ms: int) -> dict:
        """Record one confirmation and return the updated claim."""
        with self._write():
            row = self.db.execute(
                "SELECT claim_id FROM mem_claims WHERE claim_id=?", (claim_id,)).fetchone()
            if row is None:
                raise ValueError(f"claim not found: {claim_id}")
            seq = self._bump_seq()
            self.db.execute(
                "UPDATE mem_claims SET last_confirmed_at=?, version=version+1, updated_seq=?, "
                "updated_at_ms=? WHERE claim_id=?", (confirmed_at, seq, now_ms, claim_id))
        return self.get_claim(claim_id)

    def revoke_claim(self, claim_id: str, *, revoked_at: str, reason: str,
                     now_ms: int) -> dict:
        """Keep the claim and its wording, recording its revocation and reason."""
        with self._write():
            row = self.db.execute(
                "SELECT claim_id FROM mem_claims WHERE claim_id=?", (claim_id,)).fetchone()
            if row is None:
                raise ValueError(f"claim not found: {claim_id}")
            seq = self._bump_seq()
            self.db.execute(
                "UPDATE mem_claims SET state='revoked', revoked_at=?, revoked_reason=?, "
                "version=version+1, updated_seq=?, updated_at_ms=? WHERE claim_id=?",
                (revoked_at, reason, seq, now_ms, claim_id))
        return self.get_claim(claim_id)

    def _hydrate_claim(self, row: sqlite3.Row) -> dict:
        """One normalized claim dict, its ordered quotes, programs and supersession links."""
        claim_id = row["claim_id"]
        quotes = [{"ref": quote["ref"], "text": quote["quote_text"]} for quote in self.db.execute(
            "SELECT ref, quote_text FROM mem_claim_quotes WHERE claim_id=? ORDER BY ord",
            (claim_id,))]
        programs = [item["program_ap"] for item in self.db.execute(
            "SELECT program_ap FROM mem_claim_programs WHERE claim_id=? ORDER BY program_ap",
            (claim_id,))]
        supersedes = [item["superseded_claim_id"] for item in self.db.execute(
            "SELECT superseded_claim_id FROM mem_claim_supersedes WHERE claim_id=? "
            "ORDER BY superseded_claim_id", (claim_id,))]
        superseded_by = [item["claim_id"] for item in self.db.execute(
            "SELECT claim_id FROM mem_claim_supersedes WHERE superseded_claim_id=? "
            "ORDER BY claim_id", (claim_id,))]
        return {
            "id": claim_id, "claim_id": claim_id, "level": 4, "topic": row["topic_slug"],
            "heading": row["heading"], "body": row["body"], "kind": row["kind"],
            "scope": row["scope"], "state": row["state"], "said_at": row["said_at"],
            "holds_until": row["holds_until"],
            "confirmed_at": row["last_confirmed_at"],
            "last_confirmed_at": row["last_confirmed_at"],
            "programs": programs, "quotes": quotes, "supersedes": supersedes,
            "superseded_by": superseded_by[0] if superseded_by else None,
            "revoked": ({"at": row["revoked_at"], "reason": row["revoked_reason"]}
                        if row["revoked_at"] else None),
            "unverified": bool(row["unverified"]), "version": row["version"],
            "updated_seq": row["updated_seq"], "created_at_ms": row["created_at_ms"],
            "updated_at_ms": row["updated_at_ms"],
        }

    def get_claim(self, claim_id: str) -> dict | None:
        row = self.db.execute(
            "SELECT * FROM mem_claims WHERE claim_id=?", (claim_id,)).fetchone()
        return None if row is None else self._hydrate_claim(row)

    def list_claims(self, *, topic: str | None = None,
                    state: str | None = None) -> list[dict]:
        sql, args = "SELECT * FROM mem_claims", []
        clauses = []
        if topic:
            clauses.append("topic_slug=?")
            args.append(topic)
        if state:
            clauses.append("state=?")
            args.append(state)
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY created_at_ms, claim_id"
        return [self._hydrate_claim(row) for row in self.db.execute(sql, args)]

    def list_topics(self) -> list[dict]:
        return [{"slug": row["slug"], "title": row["title"],
                 "updated_at_ms": row["updated_at_ms"], "claims": row["claims"]}
                for row in self.db.execute(
                    "SELECT t.slug, t.title, t.updated_at_ms, "
                    "(SELECT count(*) FROM mem_claims c WHERE c.topic_slug=t.slug) AS claims "
                    "FROM mem_claim_topics t ORDER BY t.slug")]

    def topic_payload(self, slug: str, *, header: str | None = None) -> dict:
        """Render input for one topic file: title, formatted blockquote header, every claim."""
        row = self.db.execute(
            "SELECT * FROM mem_claim_topics WHERE slug=?", (slug,)).fetchone()
        if row is None:
            raise ValueError(f"claim topic not found: {slug}")
        if header is None or not str(header).strip():
            formatted = f"> {row['title']}"
        else:
            formatted = "\n".join(line if line.startswith(">") else "> " + line
                                  for line in str(header).splitlines())
        claims = [self._hydrate_claim(claim) for claim in self.db.execute(
            "SELECT * FROM mem_claims WHERE topic_slug=? ORDER BY created_at_ms, claim_id",
            (slug,))]
        return {"slug": slug, "title": row["title"], "header": formatted, "claims": claims}

    # ------------------------------------------------------------------ claim-writer runs

    def allocate_run_id(self, when: datetime) -> str:
        """Mint the next unused CW-YYYYMMDD-HHMMSS, stepping seconds past a collision."""
        stamp = when
        while True:
            candidate = memory_ids.format_run_id("CW", stamp)
            if self.db.execute("SELECT 1 FROM mem_claim_runs WHERE run_id=?",
                               (candidate,)).fetchone() is None:
                return candidate
            stamp += timedelta(seconds=1)

    def create_run(self, run_id: str, *, state: str = "starting", started_at_ms: int,
                   session_id: str | None = None, seat: str | None = None,
                   summary: dict | None = None, error: str | None = None) -> dict:
        run_id = memory_ids.parse_id(run_id, expected_kind="CW").canonical
        state = vocab.validate_enum(state, CLAIM_RUN_STATES, "claim run state")
        with self._write():
            self.db.execute(
                "INSERT INTO mem_claim_runs(run_id, state, started_at_ms, finished_at_ms, "
                "session_id, seat, summary_json, error) VALUES(?,?,?,?,?,?,?,?)",
                (run_id, state, int(started_at_ms), None, session_id, seat,
                 json.dumps(summary or {}, ensure_ascii=False), error))
        return self.get_run(run_id)

    def record_run_day(self, run_id: str, day: str, *, turn_count: int,
                       digest_sha: str | None = None) -> None:
        with self._write():
            self.db.execute(
                "INSERT INTO mem_claim_run_days(run_id, day, turn_count, digest_sha) "
                "VALUES(?,?,?,?) ON CONFLICT(run_id, day) DO UPDATE SET "
                "turn_count=excluded.turn_count, digest_sha=excluded.digest_sha",
                (run_id, day, int(turn_count), digest_sha))

    def update_run(self, run_id: str, *, state: str | None = None,
                   finished_at_ms: int | None = None, session_id: str | None = None,
                   seat: str | None = None, summary: dict | None = None,
                   error: str | None = None) -> dict:
        """Update one run; a supplied summary dict is merged into its stored JSON."""
        row = self.db.execute(
            "SELECT * FROM mem_claim_runs WHERE run_id=?", (run_id,)).fetchone()
        if row is None:
            raise ValueError(f"claim-writer run not found: {run_id}")
        if state is not None:
            state = vocab.validate_enum(state, CLAIM_RUN_STATES, "claim run state")
        merged = None
        if summary is not None:
            merged = json.loads(row["summary_json"] or "{}")
            if not isinstance(merged, dict):
                merged = {}
            merged.update(summary)
        with self._write():
            self.db.execute(
                "UPDATE mem_claim_runs SET state=?, finished_at_ms=?, session_id=?, seat=?, "
                "summary_json=?, error=? WHERE run_id=?",
                (state if state is not None else row["state"],
                 finished_at_ms if finished_at_ms is not None else row["finished_at_ms"],
                 session_id if session_id is not None else row["session_id"],
                 seat if seat is not None else row["seat"],
                 json.dumps(merged, ensure_ascii=False) if merged is not None
                 else row["summary_json"],
                 error if error is not None else row["error"], run_id))
        return self.get_run(run_id)

    def get_run(self, run_id: str) -> dict | None:
        row = self.db.execute(
            "SELECT * FROM mem_claim_runs WHERE run_id=?", (run_id,)).fetchone()
        if row is None:
            return None
        record = json.loads(row["summary_json"] or "{}")
        if not isinstance(record, dict):
            record = {}
        record.update({
            "run": row["run_id"], "run_id": row["run_id"], "state": row["state"],
            "started_at": row["started_at_ms"], "started_at_ms": row["started_at_ms"],
            "finished_at": row["finished_at_ms"], "finished_at_ms": row["finished_at_ms"],
            "session": row["session_id"], "session_id": row["session_id"],
            "seat": row["seat"], "error": row["error"],
            "days": [{"day": day["day"], "turn_count": day["turn_count"],
                      "digest_sha": day["digest_sha"]} for day in self.db.execute(
                "SELECT day, turn_count, digest_sha FROM mem_claim_run_days "
                "WHERE run_id=? ORDER BY day", (run_id,))],
        })
        return record

    def list_runs(self, *, limit: int | None = None) -> list[dict]:
        sql = "SELECT run_id FROM mem_claim_runs ORDER BY started_at_ms DESC, run_id DESC"
        args: list[Any] = []
        if limit is not None:
            sql += " LIMIT ?"
            args.append(int(limit))
        return [run for run in (self.get_run(row["run_id"])
                                for row in self.db.execute(sql, args)) if run]

    def has_finished_since(self, since_ms: int) -> bool:
        """Bounded 1-row check for whether any run finished on or after since_ms."""
        row = self.db.execute(
            "SELECT 1 FROM mem_claim_runs WHERE state='finished' AND finished_at_ms >= ? LIMIT 1",
            (int(since_ms),),
        ).fetchone()
        return row is not None

    def newest_finished(self) -> dict | None:
        """Bounded 1-row lookup of the newest finished run (the sole window anchor)."""
        row = self.db.execute(
            "SELECT run_id FROM mem_claim_runs WHERE state='finished' "
            "ORDER BY started_at_ms DESC, run_id DESC LIMIT 1",
        ).fetchone()
        return self.get_run(row["run_id"]) if row is not None else None

    def active_or_awaiting_drain(self) -> list[dict]:
        """Bounded lookup of active running runs and timed_out runs still awaiting drain."""
        rows = self.db.execute(
            "SELECT run_id FROM mem_claim_runs "
            "WHERE (state='running' OR (state='timed_out' AND finished_at_ms IS NULL)) "
            "AND session_id IS NOT NULL "
            "ORDER BY started_at_ms DESC, run_id DESC",
        ).fetchall()
        return [run for run in (self.get_run(row["run_id"]) for row in rows) if run]

    def interrupted_starting(self) -> list[dict]:
        """Bounded lookup of starting rows whose launcher exited before session writeback."""
        rows = self.db.execute(
            "SELECT run_id FROM mem_claim_runs "
            "WHERE state='starting' AND session_id IS NULL "
            "ORDER BY started_at_ms ASC, run_id ASC",
        ).fetchall()
        return [run for run in (self.get_run(row["run_id"]) for row in rows) if run]

    def mark_running_if_starting(self, run_id: str, session_id: str) -> dict:
        """Monotone CAS: starting -> running + session_id; preserves early finish without regressing state."""
        with self._write():
            cur = self.db.execute(
                "UPDATE mem_claim_runs SET state='running', session_id=? "
                "WHERE run_id=? AND state='starting'",
                (session_id, run_id),
            )
            if cur.rowcount == 0:
                exists = self.db.execute(
                    "SELECT 1 FROM mem_claim_runs WHERE run_id=?", (run_id,)
                ).fetchone()
                if exists is None:
                    raise ValueError(f"claim-writer run not found: {run_id}")
                self.db.execute(
                    "UPDATE mem_claim_runs SET session_id=? "
                    "WHERE run_id=? AND session_id IS NULL",
                    (session_id, run_id),
                )
        return self.get_run(run_id)

    def mark_timed_out(self, run_id: str, *, error: str) -> dict:
        """Mark a running run timed_out with finished_at_ms=NULL (awaiting drain)."""
        with self._write():
            cur = self.db.execute(
                "UPDATE mem_claim_runs SET state='timed_out', finished_at_ms=NULL, error=? "
                "WHERE run_id=? AND state='running'",
                (error, run_id),
            )
            if cur.rowcount == 0:
                row = self.db.execute(
                    "SELECT state FROM mem_claim_runs WHERE run_id=?", (run_id,)
                ).fetchone()
                if row is None:
                    raise ValueError(f"claim-writer run not found: {run_id}")
                raise RunNotRunningError(f"run_not_running: {run_id} is in state {row['state']!r}")
        return self.get_run(run_id)

    def mark_failed_null_session(self, run_id: str, *, finished_at_ms: int, error: str) -> dict:
        """Mark a run failed with session_id=NULL explicitly."""
        with self._write():
            cur = self.db.execute(
                "UPDATE mem_claim_runs SET state='failed', session_id=NULL, "
                "finished_at_ms=?, error=? WHERE run_id=?",
                (int(finished_at_ms), error, run_id),
            )
            if cur.rowcount == 0:
                raise ValueError(f"claim-writer run not found: {run_id}")
        return self.get_run(run_id)

    def require_running(self, run_id: str) -> dict:
        """Refuse with RunNotRunningError unless run_id exists and has state='running'."""
        run = self.get_run(run_id)
        if run is None:
            raise ValueError(f"claim-writer run not found: {run_id}")
        if run["state"] != "running":
            raise RunNotRunningError(f"run_not_running: {run_id} is in state {run['state']!r}")
        return run

    def finish_run(self, run_id: str, finished_at_ms: int) -> dict:
        """Strict CAS running -> finished; refuses run_not_running after cutoff or failure."""
        with self._write():
            cur = self.db.execute(
                "UPDATE mem_claim_runs SET state='finished', finished_at_ms=? "
                "WHERE run_id=? AND state='running'",
                (int(finished_at_ms), run_id),
            )
            if cur.rowcount == 0:
                row = self.db.execute(
                    "SELECT state FROM mem_claim_runs WHERE run_id=?", (run_id,)
                ).fetchone()
                if row is None:
                    raise ValueError(f"claim-writer run not found: {run_id}")
                raise RunNotRunningError(f"run_not_running: {run_id} is in state {row['state']!r}")
        return self.get_run(run_id)

    # @beacon[
    #   id=memory-claims-store@ClaimsStore.prune_runs,
    #   slice_labels=opc-memory,opc-trim,
    #   kind=ast,
    #   comment=Prunes aged claim-writer runs under U9H-3's end-fact predicate: a timed_out run stays retained_awaiting_drain until finished_at_ms is stamped, its Claude/Neon writer reads process gone, or its OpenCode writer is closed under Room.session_is_closed (the flag or an everyday park; an idle park is still open).,
    # ]
    def prune_runs(
        self,
        *,
        keep_days: int | float | None,
        now_ms: int | None = None,
        room: Any = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Prune aged mem_claim_runs rows under U9H-3's exact end-fact predicate (zero code default).

        A timed_out OpenCode run leaves retained_awaiting_drain once Room.session_is_closed holds for its writer."""
        from engine.room import Room

        total = int(self.db.execute("SELECT count(*) FROM mem_claim_runs").fetchone()[0])
        if keep_days is None:
            return {
                "dropped": 0,
                "run_ids": [],
                "kept": total,
                "dry_run": dry_run,
                "why": "claims_run_retention_days not configured",
            }
        if isinstance(keep_days, bool) or not isinstance(keep_days, (int, float)) or keep_days <= 0:
            raise ValueError(f"claims_run_retention_days must be a positive number or null, got {keep_days!r}")
        now = _now_ms() if now_ms is None else int(now_ms)
        cutoff = now - int(keep_days * DAY_MS)
        newest_fin = self.newest_finished()
        anchor_id = newest_fin["run_id"] if newest_fin is not None else None
        rows = self.db.execute(
            "SELECT run_id, state, started_at_ms, finished_at_ms, session_id "
            "FROM mem_claim_runs "
            "WHERE COALESCE(finished_at_ms, started_at_ms) < ? "
            "ORDER BY started_at_ms ASC, run_id ASC",
            (cutoff,),
        ).fetchall()
        eligible: list[str] = []
        retained_awaiting_drain: list[str] = []
        for row in rows:
            rid = row["run_id"]
            st = row["state"]
            if rid == anchor_id or st in ("starting", "running"):
                continue
            if st == "timed_out" and row["finished_at_ms"] is None:
                sid = row["session_id"]
                if sid is None:
                    eligible.append(rid)
                    continue
                if room is None:
                    retained_awaiting_drain.append(rid)
                    continue
                try:
                    ans = room.session(sid, live=True)
                except Exception:
                    retained_awaiting_drain.append(rid)
                    continue
                if not isinstance(ans, dict) or ans.get("ok") is not True or not isinstance(ans.get("data"), dict):
                    retained_awaiting_drain.append(rid)
                    continue
                sdata = ans["data"]
                engine = sdata.get("engine")
                if engine in ("claude", "antigravity") and sdata.get("process") == "gone":
                    eligible.append(rid)
                elif engine == "opencode" and Room.session_is_closed(sdata):
                    # Core close semantics: the flag, or an everyday park; an idle-parked writer is still open.
                    eligible.append(rid)
                else:
                    retained_awaiting_drain.append(rid)
                continue
            eligible.append(rid)
        if eligible and not dry_run:
            with self._write():
                self.db.executemany(
                    "DELETE FROM mem_claim_runs WHERE run_id=?",
                    [(rid,) for rid in eligible],
                )
            self.db.execute("PRAGMA incremental_vacuum").fetchall()
        return {
            "dropped": len(eligible),
            "run_ids": eligible,
            "kept": total - len(eligible),
            "retained_awaiting_drain": retained_awaiting_drain,
            "dry_run": dry_run,
        }

    # ------------------------------------------------------------------ S10 ledger & reader

    def record_s10_applied(self, request_id: str, action: str, *,
                           target_slug: str | None = None, git_sha: str | None = None,
                           applied_at_ms: int | None = None) -> None:
        """Record the real commit a one-way S10 render request produced."""
        if action not in _S10_ACTIONS:
            raise ValueError(f"invalid S10 action: {action!r}")
        with self._write():
            self.db.execute(
                "INSERT OR REPLACE INTO mem_s10_applied_requests(request_id, action, "
                "target_slug, git_sha, applied_at_ms) VALUES(?,?,?,?,?)",
                (request_id, action, target_slug, git_sha,
                 int(applied_at_ms if applied_at_ms is not None else _now_ms())))

    def changed_since(self, store_id: str | None, last_seq: int = 0, *,
                      full: bool = False) -> dict:
        """Claims changed after ``last_seq`` for one store instance; full on any identity doubt."""
        meta = self.meta()
        current_id, current_seq = meta["store_id"], int(meta["seq"])
        full_rebuild = bool(full or not store_id or store_id != current_id
                            or last_seq < 0 or last_seq > current_seq)
        if full_rebuild:
            rows = self.db.execute(
                "SELECT * FROM mem_claims ORDER BY updated_seq, claim_id").fetchall()
        else:
            rows = self.db.execute(
                "SELECT * FROM mem_claims WHERE updated_seq > ? ORDER BY updated_seq, claim_id",
                (int(last_seq),)).fetchall()
        topics = {row["slug"]: {"slug": row["slug"], "title": row["title"],
                                "updated_at_ms": row["updated_at_ms"]}
                  for row in self.db.execute("SELECT * FROM mem_claim_topics")}
        return {"store_id": current_id, "seq": current_seq, "full_rebuild": full_rebuild,
                "claims": [self._hydrate_claim(row) for row in rows], "topics": topics}
