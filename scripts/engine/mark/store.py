"""The marks owner: one SQLite writer for the mark_* tables, CAS mutations and C8 note history.

Zero filesystem and network I/O: every read and write goes through the engine store as module ``mark``.
"""
from __future__ import annotations

from dataclasses import dataclass
from difflib import SequenceMatcher
import hashlib
import json
import re
import time
import uuid

from ..store import Store
from .addresses import (MarkConflictError, MarkMigrationPendingError, MarkNotFoundError,
                        backend_of_sid, subject_for_note, to_wire, validate_subject)
from .schema import ensure as ensure_schema

NOTE_LIMIT = 16000
CAPTURE_META_MAX_BYTES = 1024
CAPTURE_META_KEYS = frozenset({"role", "time", "excerpt", "seq", "backend", "label"})
TAG_COLORS = frozenset({"gray", "blue", "green", "amber", "red", "purple", "teal", "pink", "orange", "cyan"})
TAG_NAME_MAX = 40
DEVICES = frozenset({"phone", "desktop", "page", "framed"})
PART_KINDS = frozenset({"dan", "summary", "overview"})
AUTHORSHIP_SOURCES = frozenset({"human_typed", "writer_structured", "model_verified"})

MARK_KINDS = frozenset({"star", "keep", "showcase", "bookmark", "tag", "read", "name", "model"})
VIEW_ROOT_KINDS = frozenset({"node", "subtree", "dock", "group", "parcel", "estate"})
_NOTE_PAYLOAD_KEYS = ("text", "submitted", "displaced", "base", "merged")
_ATTEMPT_KEYS = ("submitted", "base", "displaced")


@dataclass(frozen=True)
class MarkRow:
    id: int
    subject: str
    kind: str
    value: str
    meta: dict
    set_at: float
    cleared_at: float | None
    version: int


@dataclass(frozen=True)
class TagDefRow:
    tag_id: str
    name: str
    color: str
    created_at: float
    updated_at: float
    cleared_at: float | None
    version: int


@dataclass(frozen=True)
class NotePartRow:
    note_id: int
    seq: int
    kind: str
    authorship_source: str
    text: str
    source_refs: list


@dataclass(frozen=True)
class NoteRow:
    id: int
    subject: str
    subject_kind: str
    subject_id: str
    text: str
    captured: str | None
    captured_sha256: str | None
    created_at: float
    updated_at: float
    noted_at: float | None
    state: str
    version: int
    parts: tuple[NotePartRow, ...] = ()
    capture_meta: dict | None = None


@dataclass(frozen=True)
class ViewRow:
    view_id: str
    root_kind: str
    root_ref: str
    render_spec: dict
    root_title: str | None
    root_description: str | None
    saved: bool
    saved_at: float | None
    saved_device: str | None
    last_opened_at: float | None
    last_device: str | None
    created_at: float
    updated_at: float
    cleared_at: float | None
    version: int


@dataclass(frozen=True)
class HistoryRow:
    id: int
    entity_kind: str
    entity_id: str
    action: str
    version: int
    operation_id: str | None
    payload: dict
    recorded_at: float


@dataclass(frozen=True)
class NoteSaveOutcome:
    outcome: str
    current: str
    kept_version_id: str | None
    snapshot_revision: str


@dataclass(frozen=True)
class ImportSummary:
    already_migrated: bool
    migrated_at: float
    counts: dict
    unmatched_defaulted_claude: tuple[str, ...] = ()
    dry_run: bool = False


@dataclass(frozen=True)
class ParityReport:
    ok: bool
    mismatches: tuple[str, ...]
    counts: dict


def note_version_id(text: str) -> str:
    """The content id of one exact note text."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _line_edits(base, changed):
    return [(a, b, changed[c:d]) for op, a, b, c, d in
            SequenceMatcher(None, base, changed, autojunk=False).get_opcodes() if op != "equal"]


def merge_note_lines(base: str, current: str, incoming: str) -> str | None:
    """Join only unambiguous non-overlapping line edits (the C8 note_saves geometry, ported pure): forward and
    reverse alignment must agree and a repeated-line deletion must not slide; an empty side, overlap, or a result
    over NOTE_LIMIT returns None so the two exact versions are kept apart instead."""
    if not current or not incoming:
        return None  # delete versus edit is kept separately
    original, left, right = (text.splitlines(keepends=True) for text in (base, current, incoming))
    edits = []
    for changed in (left, right):
        forward = _line_edits(original, changed)
        reverse = [(len(original) - b, len(original) - a, list(reversed(lines)))
                   for a, b, lines in reversed(_line_edits(list(reversed(original)), list(reversed(changed))))]
        if forward != reverse:
            return None
        for edit in forward:
            a, b, lines = edit
            # Longest-block diff can choose the same alignment in both directions even when deleting
            # one of adjacent identical lines. Such a deletion can slide and has no unique line identity.
            if not lines and a < b and ((a > 0 and original[a - 1] == original[b - 1])
                                       or (b < len(original) and original[a] == original[b])):
                return None
            if edit not in edits:
                edits.append(edit)
    edits.sort(key=lambda edit: (edit[0], edit[1]))
    for first, second in zip(edits, edits[1:]):
        a, b, _ = first
        c, d, _ = second
        if c < b or (a == b and a == c) or (c == d and c == b):
            return None
    merged, at = [], 0
    for a, b, lines in edits:
        merged.extend(original[at:a])
        merged.extend(lines)
        at = b
    merged.extend(original[at:])
    result = "".join(merged)
    return result if len(result) <= NOTE_LIMIT else None


def _mark_revision(kind: str, subject: str) -> tuple[str, str | None]:
    if kind in ("star", "keep"):
        return ("item-favorites" if subject.startswith("turn:") else "stars"), None
    if kind == "read":
        sid = subject[len("turn:"):].split("@", 1)[0]
        return "round-reads", f"{backend_of_sid(sid)}:{sid}"
    return {"showcase": ("showcase", None), "bookmark": ("bookmarks", None), "tag": ("item-tags", None),
            "name": ("session-names", None), "model": ("model-choices", None)}[kind]


def _dump(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _capture_meta_json(captured: str | None, capture_meta: dict | None = None) -> str | None:
    """Validate explicit metadata, or derive a compact allowlisted index once from the captured body."""
    explicit = capture_meta is not None
    if explicit:
        if not isinstance(capture_meta, dict) or set(capture_meta) - CAPTURE_META_KEYS:
            raise ValueError("capture_meta must be a dict with only allowlisted keys")
        meta = dict(capture_meta)
    elif captured is None:
        return None
    else:
        try:
            body = json.loads(captured)
        except (TypeError, ValueError):
            body = None
        if isinstance(body, dict):
            meta = {key: body[key] for key in CAPTURE_META_KEYS if key in body}
            source = body.get("source")
            if isinstance(source, dict):
                for key in ("seq", "backend"):
                    if key not in meta and key in source:
                        meta[key] = source[key]
            meta["excerpt"] = str(meta.get("excerpt") or body.get("text") or "")[:200]
        else:
            meta = {"excerpt": str(captured)[:200]}

    def encode():
        try:
            return json.dumps(meta, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
        except (TypeError, ValueError) as error:
            raise ValueError("capture_meta must contain JSON values") from error

    raw = encode()
    if not explicit:
        # Trim derived display prose only; the full captured body is never changed.
        for key in ("excerpt", "label"):
            while len(raw.encode("utf-8")) > CAPTURE_META_MAX_BYTES and key in meta:
                value = meta[key]
                if isinstance(value, str) and value:
                    meta[key] = value[:len(value) // 2]
                elif isinstance(value, dict) and value:
                    value = dict(value)
                    largest = max(value, key=lambda k: len(json.dumps(value[k], ensure_ascii=False)))
                    text = value[largest]
                    if isinstance(text, str) and text:
                        value[largest] = text[:len(text) // 2]
                    else:
                        value.pop(largest)
                    meta[key] = value
                else:
                    meta.pop(key)
                raw = encode()
        # Malformed legacy optional fields must not make the one-time index backfill unusable.
        while len(raw.encode("utf-8")) > CAPTURE_META_MAX_BYTES and meta:
            meta.pop(max(meta, key=lambda key: len(json.dumps(meta[key], ensure_ascii=False))))
            raw = encode()
    if len(raw.encode("utf-8")) > CAPTURE_META_MAX_BYTES:
        raise ValueError(f"capture_meta JSON is at most {CAPTURE_META_MAX_BYTES} UTF-8 bytes")
    return raw


# @beacon[
#   id=opc-marks@backfill_capture_meta,
#   slice_labels=opc-marks,opc-engine,
#   kind=ast,
#   comment=One gated writer-side Python backfill of compact allowlisted capture metadata for existing non-null captured notes. Preserve captured bytes and existing metadata; commit the capture_meta_backfilled_v1 witness with the updates so reopening is a no-op.,
# ]
def backfill_capture_meta(store) -> int:
    """Backfill once after migration; called only by a writable MarkStore initialization or note bootstrap."""
    migrated = store.read("SELECT value FROM mark_meta WHERE key='migrated_at'")
    if not migrated or not migrated[0]["value"]:
        return 0
    if store.read("SELECT 1 FROM mark_meta WHERE key='capture_meta_backfilled_v1'"):
        return 0
    with store.write("mark") as tx:
        if tx.execute("SELECT 1 FROM mark_meta WHERE key='capture_meta_backfilled_v1'").fetchone():
            return 0
        rows = tx.execute("SELECT id, captured FROM mark_notes "
                          "WHERE captured IS NOT NULL AND capture_meta_json IS NULL").fetchall()
        for row in rows:
            tx.execute("UPDATE mark_notes SET capture_meta_json=? WHERE id=?",
                       (_capture_meta_json(row["captured"]), row["id"]))
        now = time.time()
        tx.execute("INSERT INTO mark_meta(key, value, updated_at) VALUES ('capture_meta_backfilled_v1', ?, ?)",
                   (str(now), now))
        return len(rows)


def read_note_versions(store, subject_kind: str, subject_id: str) -> dict:
    """The shared read-only C8 history projection, from one snapshot; callers own the migration gate."""
    subject = subject_for_note(subject_kind, subject_id)
    entity_id = f"{subject_kind}:{subject_id}"
    with store.read_snapshot() as snap:
        rows = snap.read("SELECT * FROM mark_notes WHERE subject_kind=? AND subject_id=?",
                         (subject_kind, subject_id))
        note = rows[0] if rows else None
        current = note["text"] if (note is not None and note["state"] == "live") else ""
        found = {note_version_id(current): current} if current else {}
        evidence = []
        history = snap.read("SELECT * FROM mark_history WHERE entity_kind='note' "
                            "AND entity_id IN (?,?) ORDER BY id ASC", (entity_id, subject))
        for record in history:
            payload = json.loads(record["payload_json"]) if record["payload_json"] else {}
            evidence.append({"id": int(record["id"]), "action": record["action"],
                             "version": int(record["version"]), "operation_id": record["operation_id"],
                             "payload": payload, "recorded_at": float(record["recorded_at"])})
            texts = [payload[key] for key in _NOTE_PAYLOAD_KEYS if isinstance(payload.get(key), str)]
            for attempt in payload.get("attempts") or ():
                if isinstance(attempt, dict):
                    texts.extend(attempt[key] for key in _ATTEMPT_KEYS if isinstance(attempt.get(key), str))
            for txt in texts:
                found.setdefault(note_version_id(txt), txt)
        revision = snap.read("SELECT value FROM mark_meta WHERE key=?", (f"rev:{subject_kind}",))
        return {"schemaVersion": 1, "kind": subject_kind, "entityKey": to_wire(subject), "current": current,
                "snapshotRevision": revision[0]["value"] if revision else "0", "versionCount": len(found),
                "versions": [{"id": vid, "text": txt} for vid, txt in found.items()], "evidence": evidence}


# @beacon[
#   id=opc-marks@MarkStore,
#   slice_labels=opc-marks,opc-engine,
#   kind=ast,
#   comment=Sole mark_* writer and shared-Store reader over Store.write('mark') and batch(fn) outer transactions (zero network or filesystem I/O): CAS versions, keep/star and retained_keep invariants, C8 note history, blob-free note indexes with bounded capture metadata, and opaque views; writer open initializes schema and once-only compact capture metadata, zero schema writes on readers. Still carries pre-port tx.event and last_tx_event_id calls predating Store's removal of engine_events.,
# ]
class MarkStore:
    """Marks, notes and views on one supplied Store; sharing it never opens a second connection."""

    def __init__(self, store: Store, *, clock=time.time):
        self._store = store
        self._clock = clock
        self._migrated_ts: float | None = None
        self._capture_meta_ready = False

    # ------------------------------------------------------------------ opening and the gate

    @classmethod
    def open(cls, path=None, *, clock=time.time) -> "MarkStore":
        """Open the store, initialize the mark schema (explicit writer initialization), and return the writer."""
        store = Store.open(path)
        try:
            ensure_schema(store)
            backfill_capture_meta(store)
        except BaseException:
            store.close()
            raise
        owner = cls(store, clock=clock)
        owner._capture_meta_ready = owner.is_migrated()
        return owner

    @classmethod
    def reader(cls, path=None, *, clock=time.time) -> "MarkStore":
        """Open the existing store strictly read-only through Store.reader(), with zero PRAGMA or schema writes."""
        return cls(Store.reader(path), clock=clock)

    def close(self) -> None:
        """Close the underlying engine store."""
        self._store.close()

    @property
    def last_event_id(self) -> int | None:
        """The last committed outer transaction's event, or None for a no-op or rollback."""
        return self._store.last_tx_event_id

    def _table_exists(self, name: str) -> bool:
        return self._store.table_exists(name)

    def _migrated_value(self) -> str:
        rows = self._store.read("SELECT value FROM mark_meta WHERE key='migrated_at'")
        return rows[0]["value"] if rows else ""

    def is_migrated(self) -> bool:
        """True once the one-time import recorded migrated_at; a read-only check that never writes."""
        return self._table_exists("mark_meta") and bool(self._migrated_value())

    def require_migrated(self) -> float:
        """The recorded migrated_at, or MarkMigrationPendingError (every live path fails closed)."""
        if self._migrated_ts is not None:
            return self._migrated_ts
        if not self._table_exists("mark_meta"):
            raise MarkMigrationPendingError("mark migration pending; run oc.sh room mark import-legacy")
        raw = self._migrated_value()
        if not raw:
            raise MarkMigrationPendingError("mark migration pending; run oc.sh room mark import-legacy")
        self._migrated_ts = float(raw)
        return self._migrated_ts

    def admit_fresh(self, ts=None) -> float:
        """Admit a store with nothing to import: ensure the schema and record migrated_at.

        The one-time importer exists to move a legacy mark file; a fresh store with no legacy source has nothing
        to move, so its first writer may admit it. Callers that know a legacy file exists keep the gate closed.
        """
        ensure_schema(self._store)
        when = float(self._clock() if ts is None else ts)
        with self._store.write("mark") as tx:
            tx.execute("INSERT INTO mark_meta(key, value, updated_at) VALUES ('migrated_at', ?, ?) "
                       "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                       (str(when), self._clock()))
        return when

    def mark_migrated_for_test(self, ts=None) -> float:
        """Record migrated_at for test fixtures only; production admission is the importer's."""
        when = float(self._clock() if ts is None else ts)
        with self._store.write("mark") as tx:
            tx.execute("INSERT INTO mark_meta(key, value, updated_at) VALUES ('migrated_at', ?, ?) "
                       "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                       (str(when), self._clock()))
        return when

    # ------------------------------------------------------------------ meta and revisions

    def get_meta(self, key: str, default: str | None = None) -> str | None:
        """One mark_meta value, or the default; migrated_at is readable before the gate opens."""
        if key != "migrated_at":
            self.require_migrated()
        rows = self._store.read("SELECT value FROM mark_meta WHERE key=?", (key,))
        return rows[0]["value"] if rows else default

    def set_meta(self, key: str, value: str) -> None:
        """Upsert one mark_meta value with an atomic invalidation; an identical value is a no-op."""
        self.require_migrated()
        with self._store.write("mark") as tx:
            value = str(value)
            existing = tx.execute("SELECT value FROM mark_meta WHERE key=?", (key,)).fetchone()
            if existing is not None and existing["value"] == value:
                return
            now = float(self._clock())
            tx.execute("INSERT INTO mark_meta(key, value, updated_at) VALUES (?,?,?) "
                       "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                       (key, value, now))
            tx.event("mark.meta_changed", at=now, subject=f"meta:{key}", entity_id=key, action="set")

    def revision(self, kind: str, *, shard: str | None = None) -> str:
        """The monotonic revision counter of one HTTP kind (optionally one session shard), '0' before any bump."""
        self.require_migrated()
        key = f"rev:{kind}:{shard}" if shard else f"rev:{kind}"
        return self.get_meta(key, "0")

    def _bump_rev(self, tx, now: float, kind: str, shard: str | None = None) -> str:
        key = f"rev:{kind}:{shard}" if shard else f"rev:{kind}"
        row = tx.execute("SELECT value FROM mark_meta WHERE key=?", (key,)).fetchone()
        try:
            current = int(row["value"]) if row else 0
        except (TypeError, ValueError):
            current = 0
        nxt = str(current + 1)
        tx.execute("INSERT INTO mark_meta(key, value, updated_at) VALUES (?,?,?) "
                   "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                   (key, nxt, now))
        return nxt

    # ------------------------------------------------------------------ marks

    @staticmethod
    def _mark_row(row) -> MarkRow:
        return MarkRow(id=int(row["id"]), subject=row["subject"], kind=row["kind"], value=row["value"],
                       meta=json.loads(row["meta_json"]), set_at=float(row["set_at"]),
                       cleared_at=float(row["cleared_at"]) if row["cleared_at"] is not None else None,
                       version=int(row["version"]))

    def _lookup_mark(self, tx, subject: str, kind: str, value: str):
        if kind == "tag":
            return tx.execute("SELECT * FROM mark_marks WHERE subject=? AND kind='tag' AND value=?",
                              (subject, value)).fetchone()
        return tx.execute("SELECT * FROM mark_marks WHERE subject=? AND kind=?", (subject, kind)).fetchone()

    @staticmethod
    def _mark_entity_id(subject: str, kind: str, value: str) -> str:
        return f"{subject}|{kind}" + (f"|{value}" if kind == "tag" else "")

    def _log_mark_history(self, tx, entity_id: str, action: str, version: int, operation_id: str | None,
                          payload: dict, now: float) -> None:
        tx.execute("INSERT INTO mark_history(entity_kind, entity_id, action, version, operation_id, "
                   "payload_json, recorded_at) VALUES ('mark',?,?,?,?,?,?)",
                   (entity_id, action, version, operation_id, _dump(payload), now))

    # @beacon[
    #   id=opc-marks@MarkStore.set_mark,
    #   slice_labels=opc-marks,opc-engine,
    #   kind=ast,
    #   comment=Sole SQLite mark mutator inside Store.write('mark') (or an enclosing MarkStore.batch): unchanged active values are no-ops; activates mark_marks(kind='keep') via two paths — direct kind='keep' (requiring an active star, else MarkNotFoundError) and kind='star' on a cleared row with meta.retained_keep=True (reactivating kind='keep' before updating star in the same transaction); no archive fence or X16 hook yet.,
    # ]
    def set_mark(self, subject: str, kind: str, *, value: str = "", meta: dict | None = None,
                 expected_version: int | None = None, preserve_set_at: bool = True,
                 set_at: float | None = None, operation_id: str | None = None) -> MarkRow:
        """Insert or reactivate a mark with its event; identical active values and CAS refusals write nothing."""
        self.require_migrated()
        validate_subject(subject)
        if kind not in MARK_KINDS:
            raise ValueError(f"not a mark kind: {kind!r}")
        with self._store.write("mark") as tx:
            now = float(self._clock())
            if kind == "keep":
                star = tx.execute("SELECT * FROM mark_marks WHERE subject=? AND kind='star' AND cleared_at IS NULL",
                                  (subject,)).fetchone()
                if star is None:
                    raise MarkNotFoundError("cannot set keep on an unstarred subject")
            existing = self._lookup_mark(tx, subject, kind, value)
            if expected_version is not None and (existing is None or int(existing["version"]) != int(expected_version)):
                raise MarkConflictError(f"{subject} {kind}: expected version {expected_version}, found "
                                        f"{existing['version'] if existing is not None else 'none'}",
                                        expected=expected_version,
                                        actual=int(existing["version"]) if existing is not None else None)
            existing_meta = json.loads(existing["meta_json"]) if existing is not None else {}
            stored_meta = dict(existing_meta)
            if meta:
                stored_meta.update(meta)
            if set_at is not None:
                new_set_at = float(set_at)
            elif (preserve_set_at and existing is not None
                  and (existing["cleared_at"] is None or existing_meta.get("retained_keep") is not None
                       or subject.startswith("program:") or subject.startswith("turn:"))):
                new_set_at = float(existing["set_at"])
            else:
                new_set_at = now
            if (existing is not None and existing["cleared_at"] is None
                    and existing["value"] == value and existing_meta == stored_meta
                    and float(existing["set_at"]) == new_set_at):
                return self._mark_row(existing)
            if (kind == "star" and existing is not None and existing["cleared_at"] is not None
                    and existing_meta.get("retained_keep") is True):
                keep = tx.execute("SELECT * FROM mark_marks WHERE subject=? AND kind='keep'",
                                  (subject,)).fetchone()
                if keep is not None and keep["cleared_at"] is not None:
                    keep_version = int(keep["version"]) + 1
                    tx.execute("UPDATE mark_marks SET cleared_at=NULL, version=? WHERE id=?",
                               (keep_version, keep["id"]))
                    self._log_mark_history(tx, f"{subject}|keep", "set", keep_version, operation_id,
                                           {"subject": subject, "kind": "keep", "value": "",
                                            "restored_from": "retained_keep"}, now)
                    tx.event("mark.changed", at=now, subject=f"keep:{subject}",
                             mark_kind="keep", entity_id=subject, action="set")
                if not (meta and "retained_keep" in meta):
                    stored_meta.pop("retained_keep", None)
            if existing is None:
                new_version = 1
                cursor = tx.execute(
                    "INSERT INTO mark_marks(subject, kind, value, meta_json, set_at, cleared_at, version) "
                    "VALUES (?,?,?,?,?,NULL,1)",
                    (subject, kind, value, _dump(stored_meta), new_set_at))
                row_id = int(cursor.lastrowid)
            else:
                new_version = int(existing["version"]) + 1
                tx.execute("UPDATE mark_marks SET value=?, meta_json=?, set_at=?, cleared_at=NULL, version=? "
                           "WHERE id=?",
                           (value, _dump(stored_meta), new_set_at, new_version, existing["id"]))
                row_id = int(existing["id"])
            entity_id = self._mark_entity_id(subject, kind, value)
            self._log_mark_history(tx, entity_id, "set", new_version, operation_id,
                                   {"subject": subject, "kind": kind, "value": value,
                                    "set_at": new_set_at, "meta": stored_meta}, now)
            revision_kind, shard = _mark_revision(kind, subject)
            self._bump_rev(tx, now, revision_kind, shard)
            tx.event("mark.changed", at=now, subject=f"{kind}:{subject}",
                     mark_kind=kind, entity_id=subject, action="set")
            return self._mark_row(tx.execute("SELECT * FROM mark_marks WHERE id=?", (row_id,)).fetchone())

    def clear_mark(self, subject: str, kind: str, *, value: str = "", expected_version: int | None = None,
                   retain: bool = True, operation_id: str | None = None) -> MarkRow | None:
        """Clear one mark; clearing a star also clears its keep and (retain) records retained_keep for a later
        restar. An already cleared row is returned untouched."""
        self.require_migrated()
        validate_subject(subject)
        if kind not in MARK_KINDS:
            raise ValueError(f"not a mark kind: {kind!r}")
        with self._store.write("mark") as tx:
            now = float(self._clock())
            existing = self._lookup_mark(tx, subject, kind, value)
            if expected_version is not None and (existing is None or int(existing["version"]) != int(expected_version)):
                raise MarkConflictError(f"{subject} {kind}: expected version {expected_version}, found "
                                        f"{existing['version'] if existing is not None else 'none'}",
                                        expected=expected_version,
                                        actual=int(existing["version"]) if existing is not None else None)
            if existing is None:
                return None
            if existing["cleared_at"] is not None:
                return self._mark_row(existing)
            stored_meta = json.loads(existing["meta_json"])
            if kind == "star":
                keep = tx.execute("SELECT * FROM mark_marks WHERE subject=? AND kind='keep' AND cleared_at IS NULL",
                                  (subject,)).fetchone()
                if keep is not None:
                    keep_version = int(keep["version"]) + 1
                    tx.execute("UPDATE mark_marks SET cleared_at=?, version=? WHERE id=?",
                               (now, keep_version, keep["id"]))
                    self._log_mark_history(tx, f"{subject}|keep", "clear", keep_version, operation_id,
                                           {"subject": subject, "kind": "keep", "value": "", "retained": retain},
                                           now)
                    tx.event("mark.changed", at=now, subject=f"keep:{subject}",
                             mark_kind="keep", entity_id=subject, action="clear")
                    if retain:
                        stored_meta["retained_keep"] = True
            new_version = int(existing["version"]) + 1
            tx.execute("UPDATE mark_marks SET cleared_at=?, meta_json=?, version=? WHERE id=?",
                       (now, _dump(stored_meta), new_version, existing["id"]))
            entity_id = self._mark_entity_id(subject, kind, value)
            self._log_mark_history(tx, entity_id, "clear", new_version, operation_id,
                                   {"subject": subject, "kind": kind, "value": value, "retained": retain}, now)
            revision_kind, shard = _mark_revision(kind, subject)
            self._bump_rev(tx, now, revision_kind, shard)
            tx.event("mark.changed", at=now, subject=f"{kind}:{subject}",
                     mark_kind=kind, entity_id=subject, action="clear")
            return self._mark_row(tx.execute("SELECT * FROM mark_marks WHERE id=?", (existing["id"],)).fetchone())

    def get_mark(self, subject: str, kind: str, *, value: str = "",
                 include_cleared: bool = False) -> MarkRow | None:
        """One mark row (the active one unless include_cleared)."""
        self.require_migrated()
        validate_subject(subject)
        sql = "SELECT * FROM mark_marks WHERE subject=? AND kind=?"
        args: list = [subject, kind]
        if kind == "tag":
            sql += " AND value=?"
            args.append(value)
        if not include_cleared:
            sql += " AND cleared_at IS NULL"
        rows = self._store.read(sql, tuple(args))
        return self._mark_row(rows[0]) if rows else None

    def list_marks(self, kind: str | None = None, *, subject: str | None = None,
                   subject_range: tuple[str, str] | None = None,
                   include_cleared: bool = False) -> list[MarkRow]:
        """Mark rows by kind, exact subject or a half-open subject range (the round-reads scan)."""
        self.require_migrated()
        where, args = [], []
        if kind is not None:
            where.append("kind=?")
            args.append(kind)
        if subject is not None:
            where.append("subject=?")
            args.append(subject)
        if subject_range is not None:
            where.append("subject >= ? AND subject < ?")
            args.extend((subject_range[0], subject_range[1]))
        if not include_cleared:
            where.append("cleared_at IS NULL")
        sql = "SELECT * FROM mark_marks" + (f" WHERE {' AND '.join(where)}" if where else "")
        sql += " ORDER BY subject, kind, value"
        return [self._mark_row(row) for row in self._store.read(sql, tuple(args))]

    # ------------------------------------------------------------------ tag definitions

    @staticmethod
    def _tag_row(row) -> TagDefRow:
        return TagDefRow(tag_id=row["tag_id"], name=row["name"], color=row["color"],
                         created_at=float(row["created_at"]), updated_at=float(row["updated_at"]),
                         cleared_at=float(row["cleared_at"]) if row["cleared_at"] is not None else None,
                         version=int(row["version"]))

    @staticmethod
    def _check_tag_id(tag_id: str) -> str:
        if (not isinstance(tag_id, str) or not 4 <= len(tag_id) <= 24
                or any(not ("a" <= ch <= "z" or "0" <= ch <= "9") for ch in tag_id)):
            raise ValueError("a tag id is 4..24 lowercase letters or digits")
        return tag_id

    def put_tag_def(self, tag_id: str, *, name: str | None = None, color: str | None = None,
                    created_at: float | None = None, expected_version: int | None = None) -> TagDefRow:
        """Insert or update one tag definition under CAS; a missing name/colour keeps the stored one."""
        self.require_migrated()
        self._check_tag_id(tag_id)
        with self._store.write("mark") as tx:
            now = float(self._clock())
            existing = tx.execute("SELECT * FROM mark_tag_defs WHERE tag_id=?", (tag_id,)).fetchone()
            if expected_version is not None and (existing is None or int(existing["version"]) != int(expected_version)):
                raise MarkConflictError(f"tag {tag_id}: expected version {expected_version}, found "
                                        f"{existing['version'] if existing is not None else 'none'}",
                                        expected=expected_version,
                                        actual=int(existing["version"]) if existing is not None else None)
            if name is None:
                name = existing["name"] if existing is not None else ""
            if color is None:
                color = existing["color"] if existing is not None else ""
            if not isinstance(name, str) or not 1 <= len(name) <= TAG_NAME_MAX:
                raise ValueError(f"a tag name is 1..{TAG_NAME_MAX} characters")
            if color not in TAG_COLORS:
                raise ValueError(f"a tag colour is one of {', '.join(sorted(TAG_COLORS))}")
            if (existing is not None and existing["cleared_at"] is None
                    and existing["name"] == name and existing["color"] == color):
                return self._tag_row(existing)
            if existing is None:
                new_version = 1
                tx.execute("INSERT INTO mark_tag_defs(tag_id, name, color, created_at, updated_at, cleared_at, "
                           "version) VALUES (?,?,?,?,?,NULL,1)",
                           (tag_id, name, color, float(created_at) if created_at is not None else now, now))
            else:
                new_version = int(existing["version"]) + 1
                tx.execute("UPDATE mark_tag_defs SET name=?, color=?, updated_at=?, cleared_at=NULL, version=? "
                           "WHERE tag_id=?",
                           (name, color, now, new_version, tag_id))
            tx.execute("INSERT INTO mark_history(entity_kind, entity_id, action, version, operation_id, "
                       "payload_json, recorded_at) VALUES ('tag_def',?,'set',?,NULL,?,?)",
                       (tag_id, new_version, _dump({"tag_id": tag_id, "name": name, "color": color}), now))
            self._bump_rev(tx, now, "item-tags")
            tx.event("mark.tag_def_changed", at=now, subject=f"tag_def:{tag_id}",
                     entity_id=tag_id, action="put")
            return self._tag_row(tx.execute("SELECT * FROM mark_tag_defs WHERE tag_id=?", (tag_id,)).fetchone())

    def delete_tag_def(self, tag_id: str, *, expected_version: int | None = None) -> int:
        """Clear one tag definition and every active assignment of it in ONE transaction; → assignments cleared."""
        self.require_migrated()
        with self._store.write("mark") as tx:
            now = float(self._clock())
            existing = tx.execute("SELECT * FROM mark_tag_defs WHERE tag_id=?", (tag_id,)).fetchone()
            if expected_version is not None and (existing is None or int(existing["version"]) != int(expected_version)):
                raise MarkConflictError(f"tag {tag_id}: expected version {expected_version}, found "
                                        f"{existing['version'] if existing is not None else 'none'}",
                                        expected=expected_version,
                                        actual=int(existing["version"]) if existing is not None else None)
            if existing is None:
                return 0
            if existing["cleared_at"] is None:
                new_version = int(existing["version"]) + 1
                tx.execute("UPDATE mark_tag_defs SET cleared_at=?, updated_at=?, version=? WHERE tag_id=?",
                           (now, now, new_version, tag_id))
                tx.execute("INSERT INTO mark_history(entity_kind, entity_id, action, version, operation_id, "
                           "payload_json, recorded_at) VALUES ('tag_def',?,'clear',?,NULL,?,?)",
                           (tag_id, new_version, _dump({"tag_id": tag_id}), now))
                tx.event("mark.tag_def_changed", at=now, subject=f"tag_def:{tag_id}",
                         entity_id=tag_id, action="delete")
            assignments = tx.execute("SELECT * FROM mark_marks WHERE kind='tag' AND value=? "
                                     "AND cleared_at IS NULL", (tag_id,)).fetchall()
            for assignment in assignments:
                self.clear_mark(assignment["subject"], "tag", value=tag_id)
            if existing["cleared_at"] is None:
                self._bump_rev(tx, now, "item-tags")
            return len(assignments)

    def get_tag_def(self, tag_id: str, *, include_cleared: bool = False) -> TagDefRow | None:
        """One tag definition by its primary key, without scanning the route's full vocabulary."""
        self.require_migrated()
        rows = self._store.read("SELECT * FROM mark_tag_defs WHERE tag_id=?", (tag_id,))
        if not rows or (rows[0]["cleared_at"] is not None and not include_cleared):
            return None
        return self._tag_row(rows[0])

    def list_tag_defs(self, *, include_cleared: bool = False) -> list[TagDefRow]:
        """Tag definitions, live ones only unless include_cleared."""
        self.require_migrated()
        sql = "SELECT * FROM mark_tag_defs" + ("" if include_cleared else " WHERE cleared_at IS NULL")
        return [self._tag_row(row) for row in self._store.read(sql + " ORDER BY tag_id")]

    # ------------------------------------------------------------------ notes (C8)

    @staticmethod
    def _part_row(row) -> NotePartRow:
        return NotePartRow(note_id=int(row["note_id"]), seq=int(row["seq"]), kind=row["kind"],
                           authorship_source=row["authorship_source"], text=row["text"],
                           source_refs=json.loads(row["source_refs_json"]))

    def _note_row(self, row, parts=()) -> NoteRow:
        return NoteRow(id=int(row["id"]), subject=row["subject"], subject_kind=row["subject_kind"],
                       subject_id=row["subject_id"], text=row["text"], captured=row["captured"],
                       captured_sha256=row["captured_sha256"], created_at=float(row["created_at"]),
                       updated_at=float(row["updated_at"]),
                       noted_at=float(row["noted_at"]) if row["noted_at"] is not None else None,
                       state=row["state"], version=int(row["version"]),
                       parts=tuple(self._part_row(part) for part in parts),
                       capture_meta=(json.loads(row["capture_meta_json"])
                                     if "capture_meta_json" in row.keys() and row["capture_meta_json"] else None))

    @staticmethod
    def _checked_parts(parts) -> list[dict]:
        checked = []
        for part in parts:
            if not isinstance(part, dict):
                raise ValueError("a note part is a dict")
            kind, source, text = part.get("kind"), part.get("authorship_source"), part.get("text")
            refs = part.get("source_refs", [])
            if kind not in PART_KINDS:
                raise ValueError(f"a note part kind is one of {', '.join(sorted(PART_KINDS))}")
            if source not in AUTHORSHIP_SOURCES:
                raise ValueError(f"a note part authorship_source is one of {', '.join(sorted(AUTHORSHIP_SOURCES))}")
            if not isinstance(text, str) or not isinstance(refs, list):
                raise ValueError("a note part carries a text string and a source_refs list")
            checked.append({"kind": kind, "authorship_source": source, "text": text, "source_refs": refs})
        return checked

    def _log_note_history(self, tx, entity_id: str, action: str, version: int, operation_id: str | None,
                          payload: dict, now: float) -> None:
        tx.execute("INSERT INTO mark_history(entity_kind, entity_id, action, version, operation_id, "
                   "payload_json, recorded_at) VALUES ('note',?,?,?,?,?,?)",
                   (entity_id, action, version, operation_id, _dump(payload), now))

    def _replace_note_parts(self, tx, note_id: int, parts, final_text: str, submitted: str) -> None:
        """Replace the note's typed parts atomically: validated client parts while the words are the
        submitted bytes, else a validated checksum envelope's own typed spans, else Dan's one part."""
        tx.execute("DELETE FROM mark_note_parts WHERE note_id=?", (note_id,))
        if parts is not None and final_text == submitted:
            for seq, part in enumerate(parts):
                tx.execute("INSERT INTO mark_note_parts(note_id, seq, kind, authorship_source, text, "
                           "source_refs_json) VALUES (?,?,?,?,?,?)",
                           (note_id, seq, part["kind"], part["authorship_source"], part["text"],
                            _dump(part["source_refs"])))
        elif final_text != "":
            try:
                from memory.note_parts import labelled
            except Exception:  # noqa: BLE001 — the decomposition is an optimisation, never a failure
                labelled = None
            spans = None
            if labelled is not None:
                try:
                    spans = labelled(final_text)
                except Exception:  # noqa: BLE001 — an unreadable envelope is an ordinary manual note
                    spans = None
            if spans:
                for seq, span in enumerate(spans):
                    tx.execute("INSERT INTO mark_note_parts(note_id, seq, kind, authorship_source, text, "
                               "source_refs_json) VALUES (?,?,?,'writer_structured',?,'[]')",
                               (note_id, seq, span["kind"], span["text"]))
            else:
                tx.execute("INSERT INTO mark_note_parts(note_id, seq, kind, authorship_source, text, "
                           "source_refs_json) VALUES (?,0,'dan','human_typed',?,'[]')", (note_id, final_text))

    # @beacon[
    #   id=opc-marks@MarkStore.put_note,
    #   slice_labels=opc-marks,opc-engine,
    #   kind=ast,
    #   comment=The sole C8 note writer and atomic mark.note_changed event: validate allowlisted capture_meta within 1024 UTF-8 bytes or derive it once from captured, preserving prior metadata on text-only edits. Unchanged submissions emit nothing; saves, merges and displaced retries retain exact history, CAS and atomic parts semantics inside one mark transaction.,
    # ]
    def put_note(self, subject_kind: str, subject_id: str, *, text: str | None = None, parts=None,
                 captured: str | None = None, captured_sha256: str | None = None, base: str | None = None,
                 operation_id: str | None = None, retry: bool = False, expected_version: int | None = None,
                 normalize=None, capture_meta: dict | None = None) -> tuple[NoteRow, NoteSaveOutcome]:
        """Save one C8 note, its bounded capture index and its invalidation event, returning the stored row and outcome."""
        self.require_migrated()
        meta_json = _capture_meta_json(captured, capture_meta)
        if not self._capture_meta_ready:
            ensure_schema(self._store)
            backfill_capture_meta(self._store)
            self._capture_meta_ready = True
        subject = subject_for_note(subject_kind, subject_id)
        checked_parts = self._checked_parts(parts) if parts is not None else None
        raw_submitted = text if text is not None else (
            "".join(part["text"] for part in checked_parts) if checked_parts is not None else "")
        submitted = normalize(raw_submitted) if normalize else raw_submitted
        compared_base = (normalize(base) if (normalize and base is not None) else base)
        if len(submitted) > NOTE_LIMIT:
            raise ValueError(f"a note is at most {NOTE_LIMIT} characters")
        if captured is not None and captured_sha256 is None:
            captured_sha256 = hashlib.sha256(captured.encode("utf-8")).hexdigest()
        entity_id = f"{subject_kind}:{subject_id}"
        with self._store.write("mark") as tx:
            now = float(self._clock())
            existing = tx.execute("SELECT * FROM mark_notes WHERE subject_kind=? AND subject_id=?",
                                  (subject_kind, subject_id)).fetchone()
            if expected_version is not None and (existing is None or int(existing["version"]) != int(expected_version)):
                raise MarkConflictError(f"{entity_id}: expected version {expected_version}, found "
                                        f"{existing['version'] if existing is not None else 'none'}",
                                        expected=expected_version,
                                        actual=int(existing["version"]) if existing is not None else None)
            current = existing["text"] if (existing is not None and existing["state"] == "live") else ""
            if existing is None:
                outcome, final_text, kept_vid = "saved", submitted, None
                new_version = 1
                cursor = tx.execute(
                    "INSERT INTO mark_notes(subject, subject_kind, subject_id, text, captured, captured_sha256, "
                    "created_at, updated_at, noted_at, capture_meta_json, state, version) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,'live',1)",
                    (subject, subject_kind, subject_id, final_text, captured, captured_sha256, now, now,
                     now if final_text != "" else None, meta_json))
                note_id = int(cursor.lastrowid)
                self._log_note_history(tx, entity_id, "put", 1, operation_id,
                                       {"text": final_text, "submitted": raw_submitted}, now)
            elif (submitted == current and checked_parts is None and captured is None and capture_meta is None
                  and existing["state"] == "live"):
                return (self._note_row(existing),
                        NoteSaveOutcome("unchanged", current, None, self.revision(subject_kind)))
            else:
                note_id = int(existing["id"])
                new_version = int(existing["version"]) + 1
                if submitted == current or (compared_base is not None and compared_base == current):
                    outcome, final_text, kept_vid = "saved", submitted, None
                    prior = {"text": current, "submitted": raw_submitted}
                    if base is not None:
                        prior["base"] = base
                    self._log_note_history(tx, entity_id, "put", int(existing["version"]), operation_id, prior, now)
                elif retry is True:
                    outcome, final_text, kept_vid = "displaced", current, note_version_id(raw_submitted)
                    self._log_note_history(tx, entity_id, "retry", int(existing["version"]), operation_id,
                                           {"submitted": raw_submitted, "base": base, "current": current}, now)
                elif compared_base is None:
                    outcome, final_text, kept_vid = "saved", submitted, None
                    prior = {"text": current, "submitted": raw_submitted}
                    if base is not None:
                        prior["base"] = base
                    self._log_note_history(tx, entity_id, "put", int(existing["version"]), operation_id, prior, now)
                else:
                    merged = merge_note_lines(compared_base, current, submitted)
                    if merged is not None:
                        outcome, final_text, kept_vid = "merged", merged, note_version_id(current)
                        self._log_note_history(tx, entity_id, "merge", int(existing["version"]), operation_id,
                                               {"submitted": raw_submitted, "base": base, "displaced": current,
                                                "merged": merged}, now)
                    else:
                        outcome, final_text, kept_vid = "displaced", submitted, note_version_id(current)
                        self._log_note_history(tx, entity_id, "displaced", int(existing["version"]), operation_id,
                                               {"submitted": raw_submitted, "base": base, "displaced": current},
                                               now)
                keep_captured = existing["captured"] if captured is None else captured
                keep_sha = existing["captured_sha256"] if captured is None else captured_sha256
                keep_meta = existing["capture_meta_json"] if meta_json is None else meta_json
                new_noted_at = now if (final_text != current or existing["noted_at"] is None) else existing["noted_at"]
                tx.execute("UPDATE mark_notes SET text=?, captured=?, captured_sha256=?, capture_meta_json=?, "
                           "updated_at=?, noted_at=?, "
                           "state='live', version=? WHERE id=?",
                           (final_text, keep_captured, keep_sha, keep_meta, now, new_noted_at, new_version, note_id))
            if not (existing is not None and outcome == "displaced" and retry is True):
                self._replace_note_parts(tx, note_id, checked_parts, final_text, submitted)
            revision = self._bump_rev(tx, now, subject_kind)
            tx.event("mark.note_changed", at=now, subject=entity_id,
                     subject_kind=subject_kind, entity_id=subject_id, action="put")
            row = tx.execute("SELECT * FROM mark_notes WHERE id=?", (note_id,)).fetchone()
            part_rows = tx.execute("SELECT * FROM mark_note_parts WHERE note_id=? ORDER BY seq",
                                   (note_id,)).fetchall()
            return self._note_row(row, part_rows), NoteSaveOutcome(outcome, final_text, kept_vid, revision)

    def delete_note(self, subject_kind: str, subject_id: str, *, expected_version: int | None = None,
                    operation_id: str | None = None) -> NoteRow | None:
        """Soft-delete one note: text emptied, parts cleared, captured body preserved, prior text in history."""
        self.require_migrated()
        subject_for_note(subject_kind, subject_id)
        entity_id = f"{subject_kind}:{subject_id}"
        with self._store.write("mark") as tx:
            now = float(self._clock())
            existing = tx.execute("SELECT * FROM mark_notes WHERE subject_kind=? AND subject_id=?",
                                  (subject_kind, subject_id)).fetchone()
            if existing is None:
                return None
            if expected_version is not None and int(existing["version"]) != int(expected_version):
                raise MarkConflictError(f"{entity_id}: expected version {expected_version}, found "
                                        f"{existing['version']}", expected=expected_version,
                                        actual=int(existing["version"]))
            if existing["state"] == "deleted":
                return self._note_row(existing)
            self._log_note_history(tx, entity_id, "delete", int(existing["version"]), operation_id,
                                   {"text": existing["text"], "displaced": existing["text"]}, now)
            tx.execute("UPDATE mark_notes SET text='', state='deleted', updated_at=?, version=version+1 "
                       "WHERE id=?", (now, existing["id"]))
            tx.execute("DELETE FROM mark_note_parts WHERE note_id=?", (existing["id"],))
            self._bump_rev(tx, now, subject_kind)
            tx.event("mark.note_changed", at=now, subject=entity_id,
                     subject_kind=subject_kind, entity_id=subject_id, action="delete")
            return self._note_row(tx.execute("SELECT * FROM mark_notes WHERE id=?", (existing["id"],)).fetchone())

    def note_versions(self, subject_kind: str, subject_id: str) -> dict:
        """The shared exact C8 ?versions=1 shape, under the marks migration gate."""
        self.require_migrated()
        return read_note_versions(self._store, subject_kind, subject_id)

    def get_note(self, subject_kind: str, subject_id: str, *, include_parts: bool = False,
                 include_deleted: bool = False, include_captured: bool = True) -> NoteRow | None:
        """One note row by kind and id, optionally omitting the captured blob for a Hub PK patch."""
        self.require_migrated()
        subject_for_note(subject_kind, subject_id)
        cols = ("*" if include_captured else
                "id, subject, subject_kind, subject_id, text, NULL AS captured, captured_sha256, "
                "created_at, updated_at, noted_at, state, version")
        rows = self._store.read(f"SELECT {cols} FROM mark_notes WHERE subject_kind=? AND subject_id=?",
                                (subject_kind, subject_id))
        if not rows or (not include_deleted and rows[0]["state"] != "live"):
            return None
        parts = (self._store.read("SELECT * FROM mark_note_parts WHERE note_id=? ORDER BY seq",
                                  (rows[0]["id"],)) if include_parts else ())
        return self._note_row(rows[0], parts)

    def list_notes(self, subject_kind: str | None = None, *, include_deleted: bool = False,
                   include_parts: bool = False, include_captured: bool = True,
                   subject_prefix: str | None = None) -> list[NoteRow]:
        """Notes by kind and literal subject prefix; blob-free lists retain capture_meta."""
        self.require_migrated()
        where, args = [], []
        if subject_kind is not None:
            where.append("subject_kind=?")
            args.append(subject_kind)
        if subject_prefix is not None:
            if not isinstance(subject_prefix, str) or not subject_prefix:
                raise ValueError("subject_prefix must be a non-empty string")
            where.append("substr(subject, 1, ?)=?")
            args.extend((len(subject_prefix), subject_prefix))
        if not include_deleted:
            where.append("state='live'")
        cols = ("*" if include_captured else
                "id, subject, subject_kind, subject_id, text, NULL AS captured, captured_sha256, "
                "created_at, updated_at, noted_at, state, version")
        if not include_captured and re.search(r"\bcapture_meta_json\b", (self._store.table_sql("mark_notes") or "").lower()):
            cols += ", capture_meta_json"
        sql = f"SELECT {cols} FROM mark_notes" + (f" WHERE {' AND '.join(where)}" if where else "")
        rows = self._store.read(sql + " ORDER BY updated_at DESC, id", tuple(args))
        notes = []
        for row in rows:
            parts = (self._store.read("SELECT * FROM mark_note_parts WHERE note_id=? ORDER BY seq",
                                      (row["id"],)) if include_parts else ())
            notes.append(self._note_row(row, parts))
        return notes

    # ------------------------------------------------------------------ views

    @staticmethod
    def _view_row(row) -> ViewRow:
        return ViewRow(view_id=row["view_id"], root_kind=row["root_kind"], root_ref=row["root_ref"],
                       render_spec=json.loads(row["render_spec_json"]), root_title=row["root_title"],
                       root_description=row["root_description"], saved=bool(row["saved"]),
                       saved_at=float(row["saved_at"]) if row["saved_at"] is not None else None,
                       saved_device=row["saved_device"],
                       last_opened_at=float(row["last_opened_at"]) if row["last_opened_at"] is not None else None,
                       last_device=row["last_device"], created_at=float(row["created_at"]),
                       updated_at=float(row["updated_at"]),
                       cleared_at=float(row["cleared_at"]) if row["cleared_at"] is not None else None,
                       version=int(row["version"]))

    def _log_view_history(self, tx, view_id: str, action: str, version: int, operation_id: str | None,
                          payload: dict, now: float) -> None:
        tx.execute("INSERT INTO mark_history(entity_kind, entity_id, action, version, operation_id, "
                   "payload_json, recorded_at) VALUES ('view',?,?,?,?,?,?)",
                   (view_id, action, version, operation_id, _dump(payload), now))

    # @beacon[
    #   id=opc-marks@MarkStore.open_view,
    #   slice_labels=opc-marks,opc-engine,
    #   kind=ast,
    #   comment=Upserts one opaque view row by its unique root, refreshing metadata and recent-open evidence with an atomic mark.view_changed event carrying its saved state; no Workflowy write.,
    # ]
    def open_view(self, root_kind: str, root_ref: str, *, render_spec: dict, root_title: str | None = None,
                  root_description: str | None = None, device: str | None = None) -> ViewRow:
        """Record a recent root and its view invalidation, minting an opaque id on first sight."""
        self.require_migrated()
        if root_kind not in VIEW_ROOT_KINDS:
            raise ValueError(f"not a view root kind: {root_kind!r}")
        with self._store.write("mark") as tx:
            now = float(self._clock())
            spec_json = _dump(render_spec)
            existing = tx.execute("SELECT * FROM mark_views WHERE root_kind=? AND root_ref=?",
                                  (root_kind, root_ref)).fetchone()
            if existing is None:
                view_id = "vw_" + uuid.uuid4().hex[:16]
                version = 1
                tx.execute("INSERT INTO mark_views(view_id, root_kind, root_ref, render_spec_json, root_title, "
                           "root_description, saved, saved_at, saved_device, last_opened_at, last_device, "
                           "created_at, updated_at, cleared_at, version) "
                           "VALUES (?,?,?,?,?,?,0,NULL,NULL,?,?,?,?,NULL,1)",
                           (view_id, root_kind, root_ref, spec_json, root_title, root_description, now, device,
                            now, now))
            else:
                view_id = existing["view_id"]
                version = int(existing["version"]) + 1
                tx.execute("UPDATE mark_views SET render_spec_json=?, root_title=COALESCE(?, root_title), "
                           "root_description=COALESCE(?, root_description), last_opened_at=?, last_device=?, "
                           "cleared_at=NULL, updated_at=?, version=? WHERE view_id=?",
                           (spec_json, root_title, root_description, now, device, now, version, view_id))
            self._log_view_history(tx, view_id, "set", version, None,
                                   {"root_kind": root_kind, "root_ref": root_ref}, now)
            self._bump_rev(tx, now, "view-roots")
            tx.event("mark.view_changed", at=now, subject=f"view:{view_id}", entity_id=view_id,
                     saved=bool(existing["saved"]) if existing is not None else False, action="open")
            return self._view_row(tx.execute("SELECT * FROM mark_views WHERE view_id=?", (view_id,)).fetchone())

    def save_view(self, *, view_id: str | None = None, root_kind: str | None = None, root_ref: str | None = None,
                  render_spec: dict | None = None, root_title: str | None = None,
                  root_description: str | None = None, device: str | None = None,
                  expected_version: int | None = None) -> ViewRow:
        """Mark one view saved (star), resolving it by opaque id or by (root_kind, root_ref)."""
        self.require_migrated()
        if view_id is None and (root_kind is None or root_ref is None):
            raise ValueError("save_view needs view_id or (root_kind, root_ref)")
        with self._store.write("mark") as tx:
            now = float(self._clock())
            if view_id is not None:
                existing = tx.execute("SELECT * FROM mark_views WHERE view_id=?", (view_id,)).fetchone()
            else:
                existing = tx.execute("SELECT * FROM mark_views WHERE root_kind=? AND root_ref=?",
                                      (root_kind, root_ref)).fetchone()
            if expected_version is not None and (existing is None or int(existing["version"]) != int(expected_version)):
                raise MarkConflictError(f"view {view_id or root_ref!r}: expected version {expected_version}, found "
                                        f"{existing['version'] if existing is not None else 'none'}",
                                        expected=expected_version,
                                        actual=int(existing["version"]) if existing is not None else None)
            spec_json = _dump(render_spec) if render_spec is not None else None
            if existing is not None:
                view_id = existing["view_id"]
                version = int(existing["version"]) + 1
                tx.execute("UPDATE mark_views SET saved=1, saved_at=?, saved_device=?, "
                           "render_spec_json=COALESCE(?, render_spec_json), root_title=COALESCE(?, root_title), "
                           "root_description=COALESCE(?, root_description), cleared_at=NULL, updated_at=?, "
                           "version=? WHERE view_id=?",
                           (now, device, spec_json, root_title, root_description, now, version, view_id))
            else:
                if root_kind is None or root_ref is None or render_spec is None:
                    raise ValueError("saving a new view needs root_kind, root_ref and render_spec")
                if root_kind not in VIEW_ROOT_KINDS:
                    raise ValueError(f"not a view root kind: {root_kind!r}")
                view_id = "vw_" + uuid.uuid4().hex[:16]
                version = 1
                tx.execute("INSERT INTO mark_views(view_id, root_kind, root_ref, render_spec_json, root_title, "
                           "root_description, saved, saved_at, saved_device, last_opened_at, last_device, "
                           "created_at, updated_at, cleared_at, version) "
                           "VALUES (?,?,?,?,?,?,1,?,?,NULL,NULL,?,?,NULL,1)",
                           (view_id, root_kind, root_ref, spec_json, root_title, root_description, now, device,
                            now, now))
            self._log_view_history(tx, view_id, "save", version, None,
                                   {"root_kind": existing["root_kind"] if existing is not None else root_kind,
                                    "root_ref": existing["root_ref"] if existing is not None else root_ref}, now)
            self._bump_rev(tx, now, "view-saved")
            tx.event("mark.view_changed", at=now, subject=f"view:{view_id}", entity_id=view_id,
                     saved=True, action="save")
            return self._view_row(tx.execute("SELECT * FROM mark_views WHERE view_id=?", (view_id,)).fetchone())

    def forget_view(self, view_id: str, *, remove_recent: bool = False,
                    expected_version: int | None = None) -> ViewRow | None:
        """Unsave one view; remove_recent also drops it from recents and soft-deletes its view_recent note."""
        self.require_migrated()
        with self._store.write("mark") as tx:
            now = float(self._clock())
            existing = tx.execute("SELECT * FROM mark_views WHERE view_id=?", (view_id,)).fetchone()
            if expected_version is not None and (existing is None or int(existing["version"]) != int(expected_version)):
                raise MarkConflictError(f"view {view_id}: expected version {expected_version}, found "
                                        f"{existing['version'] if existing is not None else 'none'}",
                                        expected=expected_version,
                                        actual=int(existing["version"]) if existing is not None else None)
            if existing is None:
                return None
            if not existing["saved"] and (not remove_recent or existing["cleared_at"] is not None):
                return self._view_row(existing)
            version = int(existing["version"]) + 1
            if remove_recent:
                tx.execute("UPDATE mark_views SET saved=0, last_opened_at=NULL, cleared_at=?, updated_at=?, "
                           "version=? WHERE view_id=?", (now, now, version, view_id))
                note = tx.execute("SELECT * FROM mark_notes WHERE subject_kind='view_recent' AND subject_id=? "
                                  "AND state='live'", (view_id,)).fetchone()
                if note is not None:
                    self._log_note_history(tx, f"view_recent:{view_id}", "delete", int(note["version"]), None,
                                           {"text": note["text"], "displaced": note["text"]}, now)
                    tx.execute("UPDATE mark_notes SET text='', state='deleted', updated_at=?, "
                               "version=version+1 WHERE id=?", (now, note["id"]))
                    tx.execute("DELETE FROM mark_note_parts WHERE note_id=?", (note["id"],))
                    self._bump_rev(tx, now, "view_recent")
                    tx.event("mark.note_changed", at=now, subject=f"view_recent:{view_id}",
                             subject_kind="view_recent", entity_id=view_id, action="delete")
            else:
                tx.execute("UPDATE mark_views SET saved=0, updated_at=?, version=? WHERE view_id=?",
                           (now, version, view_id))
            self._log_view_history(tx, view_id, "forget", version, None,
                                   {"remove_recent": remove_recent,
                                    "root_kind": existing["root_kind"], "root_ref": existing["root_ref"]}, now)
            self._bump_rev(tx, now, "view-saved")
            if remove_recent:
                self._bump_rev(tx, now, "view-roots")
            tx.event("mark.view_changed", at=now, subject=f"view:{view_id}", entity_id=view_id,
                     saved=False, action="forget")
            return self._view_row(tx.execute("SELECT * FROM mark_views WHERE view_id=?", (view_id,)).fetchone())

    def get_view(self, view_id: str) -> ViewRow | None:
        """One view row by its opaque id."""
        self.require_migrated()
        rows = self._store.read("SELECT * FROM mark_views WHERE view_id=?", (view_id,))
        return self._view_row(rows[0]) if rows else None

    def get_view_by_root(self, root_kind: str, root_ref: str) -> ViewRow | None:
        """One view row by its unique root."""
        self.require_migrated()
        rows = self._store.read("SELECT * FROM mark_views WHERE root_kind=? AND root_ref=?",
                                (root_kind, root_ref))
        return self._view_row(rows[0]) if rows else None

    def list_views(self, *, saved: bool | None = None, recent: bool = False,
                   limit: int | None = None) -> list[ViewRow]:
        """View rows for the saved or recent lists."""
        self.require_migrated()
        where, args = [], []
        if saved is not None:
            where.append("saved=?")
            args.append(1 if saved else 0)
        if recent:
            where.append("cleared_at IS NULL AND last_opened_at IS NOT NULL")
        elif saved is None:
            where.append("cleared_at IS NULL")
        sql = "SELECT * FROM mark_views" + (f" WHERE {' AND '.join(where)}" if where else "")
        if recent:
            sql += " ORDER BY last_opened_at DESC, view_id"
        elif saved is not None:
            sql += " ORDER BY saved_at DESC, view_id"
        else:
            sql += " ORDER BY updated_at DESC, view_id"
        if limit is not None:
            sql += f" LIMIT {int(limit)}"
        return [self._view_row(row) for row in self._store.read(sql, tuple(args))]

    # ------------------------------------------------------------------ one transaction for a batch

    def batch(self, fn):
        """Run mutations and their per-effect events in ONE mark transaction; fn receives this store."""
        self.require_migrated()
        with self._store.write("mark"):
            return fn(self)
