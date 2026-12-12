"""Sole durable SQLite authority for level-four claims and claim-writer runs (§3.3).

``claims.sqlite3`` replaces editable ``nexus-data/memory/claims/*.md`` and
each legacy per-run JSON file under ``claims/runs/CW-*`` as the authority. The topic Markdown is a strictly
one-way S10 render of these rows; this module never reads it back except in the
one-time, strict, all-or-nothing legacy importer.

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
import re
import sqlite3
import sys
import time
from typing import Any
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from anchor_ids import parse_handle
from memory import formats, vocab
from memory import ids as memory_ids
from oc_export_git import Repo

SCHEMA_VERSION = 1
DB_MODE = 0o600
BUSY_TIMEOUT_MS = 15000
RESTORE_MARKER_NAME = "claims-restore-marker.json"

_DDL = (
    """CREATE TABLE IF NOT EXISTS mem_claims_meta(
  id INTEGER PRIMARY KEY CHECK(id = 1),
  schema_version INTEGER NOT NULL CHECK(schema_version = 1),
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
  state TEXT NOT NULL CHECK(state IN ('starting','running','finished','failed')),
  started_at_ms INTEGER NOT NULL,
  finished_at_ms INTEGER,
  session_id TEXT,
  seat TEXT,
  summary_json TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(summary_json)),
  error TEXT
)""",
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

_TOPIC_FILE = re.compile(r"memory/claims/[^/]+\.md")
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
#   comment=Sole durable SQLite authority (claims.sqlite3, 0600, WAL, synchronous=FULL, FK=ON) for L4 claims, quotes, program links, supersedes, CW runs, and one-way S10 render ledger, plus an atomic two-pass legacy Git importer, a restore-marker store_id rotation taken inside the schema transaction, and the incremental changed_since reader.,
# ]
class ClaimsStore:
    """One ``claims.sqlite3``: schema, strict legacy importer, claim and run CRUD."""

    def __init__(self, path: Path | str):
        self.path = Path(path).expanduser()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(self.path), timeout=15.0, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        os.chmod(self.path, DB_MODE)
        self.db.execute("PRAGMA journal_mode=WAL")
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
        with self._write():
            for statement in _DDL:
                self.db.execute(statement)
            self.db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            self.db.execute(
                "INSERT OR IGNORE INTO mem_claims_meta(id, schema_version, store_id, seq) "
                "VALUES(1, ?, ?, 0)", (SCHEMA_VERSION, uuid.uuid4().hex))
            if restored is not None:
                # The marker names a database vault just linked in place: a fresh identity
                # makes every reader reconcile in full instead of trusting a sequence the
                # restored copy may already have reached.
                self.db.execute(
                    "UPDATE mem_claims_meta SET store_id=? WHERE id=1", (uuid.uuid4().hex,))
        if restored is not None:
            self._consume_restore_marker(restored)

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

    # ------------------------------------------------------------------ strict legacy import

    def import_from_git(self, repo: Repo, state_dir: Path | str, *,
                        dry_run: bool = False) -> dict:
        """Import committed topic Markdown and the legacy per-run JSON once, atomically and strictly."""
        head_sha = repo.head()
        if not dry_run and head_sha and self.meta()["imported_from_git_sha"] == head_sha:
            return {"already_imported": True, "dry_run": False, "git_sha": head_sha,
                    "topics": 0, "claims": 0, "runs": 0}
        book = vocab.load_vocab()
        now_ms = _now_ms()
        topics: list[tuple[str, str]] = []
        staged_claims: list[dict] = []
        staged_runs: list[dict] = []
        for rel in sorted(path for path in repo.ls_files("memory/claims/")
                          if _TOPIC_FILE.fullmatch(path)):
            text = repo.show(rel)
            if text is None:
                raise ValueError(f"{rel}:1: committed topic file is missing from HEAD")
            parsed = formats.parse_topic_file(text, strict=True, source=rel)
            slug = Path(rel).stem
            title = str(parsed.get("title") or "").strip() or slug
            topics.append((slug, title))
            for claim in parsed["claims"]:
                staged_claims.append(self._stage_legacy_claim(
                    rel, slug, claim, book, now_ms))
        runs_root = Path(state_dir).expanduser() / "claims/runs"
        if runs_root.is_dir():
            for run_path in sorted(runs_root.glob("CW-*/run.json")):
                staged_runs.append(self._stage_legacy_run(run_path, book, now_ms))
        self._validate_superseded_claims(staged_claims)
        if dry_run:
            return {"already_imported": False, "dry_run": True, "git_sha": head_sha,
                    "topics": len(topics), "claims": len(staged_claims), "runs": len(staged_runs)}
        with self._write():
            seen_topics: set[str] = set()
            for slug, title in topics:
                self.db.execute(
                    "INSERT OR IGNORE INTO mem_claim_topics(slug, title, updated_at_ms) "
                    "VALUES(?,?,?)", (slug, title, now_ms))
                seen_topics.add(slug)
            # First pass: every claim row (and its quotes and program links) before any
            # supersession edge, so a claim may supersede one staged by a later topic file.
            for staged in staged_claims:
                claim = staged["claim"]
                seq = self._bump_seq()
                self.db.execute(
                    "INSERT INTO mem_claims(claim_id, topic_slug, heading, body, kind, scope, "
                    "state, said_at, holds_until, last_confirmed_at, revoked_at, revoked_reason, "
                    "unverified, version, updated_seq, created_at_ms, updated_at_ms) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (claim["id"], claim["topic"], claim["heading"], claim["body"],
                     claim["kind"], claim["scope"], claim["state"], claim["said_at"],
                     claim["holds_until"], claim["last_confirmed_at"], claim["revoked_at"],
                     claim["revoked_reason"], claim["unverified"], 1, seq, now_ms, now_ms))
                for order, quote in enumerate(claim["quotes"]):
                    self.db.execute(
                        "INSERT INTO mem_claim_quotes(claim_id, ord, ref, quote_text) "
                        "VALUES(?,?,?,?)", (claim["id"], order, quote["ref"], quote["text"]))
                for program in claim["programs"]:
                    self.db.execute(
                        "INSERT INTO mem_claim_programs(claim_id, program_ap) VALUES(?,?)",
                        (claim["id"], program))
            # Second pass: supersession edges, now that every superseded claim exists.
            for staged in staged_claims:
                claim = staged["claim"]
                for superseded in claim["supersedes"]:
                    self.db.execute(
                        "INSERT INTO mem_claim_supersedes(claim_id, superseded_claim_id) "
                        "VALUES(?,?)", (claim["id"], superseded))
            for run in staged_runs:
                self.db.execute(
                    "INSERT INTO mem_claim_runs(run_id, state, started_at_ms, finished_at_ms, "
                    "session_id, seat, summary_json, error) VALUES(?,?,?,?,?,?,?,?)",
                    (run["run_id"], run["state"], run["started_at_ms"], run["finished_at_ms"],
                     run["session_id"], run["seat"], run["summary_json"], run["error"]))
                for day in run["days"]:
                    self.db.execute(
                        "INSERT INTO mem_claim_run_days(run_id, day, turn_count, digest_sha) "
                        "VALUES(?,?,?,?)",
                        (run["run_id"], day["day"], day["turn_count"], day["digest_sha"]))
            self.db.execute(
                "UPDATE mem_claims_meta SET seq=?, imported_from_git_sha=?, imported_at_ms=? "
                "WHERE id=1", (self.meta()["seq"], head_sha, now_ms))
        return {"already_imported": False, "dry_run": False, "git_sha": head_sha,
                "topics": len(topics), "claims": len(staged_claims), "runs": len(staged_runs)}

    def _stage_legacy_claim(self, rel: str, slug: str, claim: dict,
                            book: vocab.MemoryVocab, now_ms: int) -> dict:
        """Validate one parsed legacy claim completely before any row is written, keeping its source line."""
        line = claim.get("_line", 1)

        def fail(detail: str) -> None:
            raise ValueError(f"{rel}:{line}: {detail}")

        try:
            cid = memory_ids.parse_id(claim.get("id"), expected_kind="CLM").canonical
        except ValueError as error:
            fail(f"invalid claim id: {claim.get('id')!r} ({error})")
        kind = self._validated(claim.get("kind"), book.claim_kinds, "claim kind", fail)
        scope = self._validated(claim.get("scope"), book.claim_scopes, "claim scope", fail)
        state = self._validated(claim.get("state"), book.claim_states, "claim state", fail)
        programs: list[str] = []
        for value in claim.get("programs") or []:
            try:
                handle = parse_handle(value)
            except ValueError:
                fail(f"invalid program handle: {value!r}")
            if handle.kind != "ap":
                fail(f"program must be an [ap:CORE] handle, not {value!r}")
            programs.append(handle.canonical)
        heading = claim.get("heading")
        if not isinstance(heading, str) or not heading.strip():
            fail("claim heading must be a non-empty string")
        quotes = []
        for item in claim.get("quotes") or []:
            if not isinstance(item, dict):
                fail("claim quotation must be a mapping")
            ref, text = item.get("ref"), item.get("text")
            if not isinstance(ref, str) or not ref.strip():
                fail("claim quotation needs a non-empty ref")
            if not isinstance(text, str) or not text.strip():
                fail("claim quotation needs non-empty text")
            quotes.append({"ref": ref, "text": text})
        body = claim.get("body")
        if not isinstance(body, str) or not body.strip():
            body = "\n\n".join(quote["text"] for quote in quotes) or heading
        said_at = claim.get("said_at")
        if not isinstance(said_at, str) or not said_at.strip():
            fail("claim said_at must be a non-empty ISO-8601 string")
        revoked = claim.get("revoked")
        revoked_at = (revoked.get("at") if isinstance(revoked, dict) else None) \
            or claim.get("revoked_at")
        revoked_reason = (revoked.get("reason") if isinstance(revoked, dict) else None) \
            or claim.get("revoked_reason")
        if state == "revoked" and not revoked_at:
            fail("revoked claim missing revoked_at")
        if state != "revoked":
            revoked_at = None
            revoked_reason = None
        supersedes: list[str] = []
        for value in claim.get("supersedes") or []:
            try:
                superseded = memory_ids.parse_id(value, expected_kind="CLM").canonical
            except ValueError as error:
                fail(f"invalid supersedes id: {value!r} ({error})")
            if superseded == cid:
                fail("a claim cannot supersede itself")
            supersedes.append(superseded)
        topic = claim.get("topic")
        if isinstance(topic, str) and topic and topic != slug:
            fail(f"claim topic {topic!r} does not match its file {slug!r}")
        return {"rel": rel, "line": line, "claim": {
            "id": cid, "topic": slug, "heading": heading.strip(), "body": body.strip(),
            "kind": kind, "scope": scope, "state": state, "said_at": said_at,
            "holds_until": claim.get("holds_until") or None,
            "last_confirmed_at": claim.get("confirmed_at") or claim.get("last_confirmed_at"),
            "revoked_at": revoked_at, "revoked_reason": revoked_reason,
            "unverified": int(bool(claim.get("unverified"))),
            "programs": programs, "quotes": quotes, "supersedes": supersedes,
        }}

    @staticmethod
    def _validate_superseded_claims(staged_claims: list[dict]) -> None:
        """Every supersession must name a claim this import stages, checked before any write."""
        staged_ids = {staged["claim"]["id"] for staged in staged_claims}
        for staged in staged_claims:
            for superseded in staged["claim"]["supersedes"]:
                if superseded not in staged_ids:
                    raise ValueError(
                        f"{staged['rel']}:{staged['line']}: "
                        f"unknown superseded claim id: {superseded!r}")

    @staticmethod
    def _validated(value, allowed: frozenset[str], field: str, fail) -> str:
        try:
            return vocab.validate_enum(value, allowed, field)
        except ValueError as error:
            fail(f"invalid {field}: {value!r}")
            raise  # unreachable; fail always raises

    def _stage_legacy_run(self, run_path: Path, book: vocab.MemoryVocab,
                          now_ms: int) -> dict:
        try:
            data = json.loads(run_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise ValueError(f"{run_path}: invalid JSON: {error}") from error
        if not isinstance(data, dict):
            raise ValueError(f"{run_path}: invalid JSON: a run record must be an object")
        try:
            run_id = memory_ids.parse_id(data.get("run"), expected_kind="CW").canonical
        except ValueError as error:
            raise ValueError(f"{run_path}: invalid run id {data.get('run')!r}") from error
        try:
            state = vocab.validate_enum(data.get("state"), book.claim_run_states, "claim run state")
        except ValueError as error:
            raise ValueError(f"{run_path}: invalid claim run state: {data.get('state')!r}") from error
        summary = {key: value for key, value in data.items() if key not in _RUN_SUMMARY_EXCLUDED}
        days = []
        for entry in data.get("digests") or []:
            if not isinstance(entry, dict):
                raise ValueError(f"{run_path}: invalid digest entry {entry!r}")
            day = entry.get("day")
            if not isinstance(day, str) or len(day) != 10:
                raise ValueError(f"{run_path}: invalid digest day {day!r}")
            days.append({"day": day, "turn_count": int(entry.get("turns") or 0),
                         "digest_sha": entry.get("digest_sha")})
        return {
            "run_id": run_id, "state": state,
            "started_at_ms": int(data.get("started_at") or now_ms),
            "finished_at_ms": int(data["finished_at"]) if data.get("finished_at") is not None else None,
            "session_id": data.get("session"), "seat": data.get("seat"),
            "summary_json": json.dumps(summary, ensure_ascii=False), "error": data.get("error"),
            "days": days,
        }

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
        state = vocab.validate_enum(state, vocab.load_vocab().claim_run_states, "claim run state")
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
            state = vocab.validate_enum(
                state, vocab.load_vocab().claim_run_states, "claim run state")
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
