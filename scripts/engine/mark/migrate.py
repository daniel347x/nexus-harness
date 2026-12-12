"""The one-time JSON→mark_* import, its read-only parity verifier and the allowlisted legacy archive.

Every retired W5-A store under <library_dir>/app-marks and <library_dir>/item-favorites is read in
place, validated and written at version 1 inside ONE Store.write("mark") transaction while every
legacy mark flock is held, so a held lock, a corrupt document or a body whose SHA-256 no longer
matches leaves the database and the Library exactly as they were. ``verify_parity`` compares values
read-only, and ``archive_legacy`` moves only the eleven retired W5-A paths after a clean parity.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
import fcntl
import hashlib
import json
from pathlib import Path
import re
import shutil
import sqlite3
import time

import oc_history_settings

from .addresses import (MarkAddressError, MarkMigrationPendingError, MarkParityError,
                        legacy_view_id, parse_legacy_view_key, to_canonical, validate_subject)
from .schema import ensure as ensure_schema
from .store import ImportSummary, ParityReport

MARK_NAMES = ("stars", "showcase", "bookmarks", "session_notes", "names",
              "view_roots", "view_saved", "model_choices", "item_tags")

# The ten HTTP mark kinds whose revision counters start at one on cut-over.
HTTP_KINDS = ("round-reads", "view-saved", "model-choices", "item-tags", "stars",
              "showcase", "bookmarks", "session-notes", "session-names", "view-roots")

ARCHIVE_APP_MARKS = ("session-pins.json", "sidebar-showcase.json", "program-bookmarks.json",
                     "session-notes.json", "session-names.json", "item-tags.json",
                     "model-choices.json", "view-saved.json", "view-roots.json",
                     "round-reads", "recovery")
ARCHIVE_ITEM_FAVORITES = "item-favorites"
ARCHIVE_DIR_NAME = "app-marks-pre-w5a-archive"

DEVICES = ("phone", "desktop", "page", "framed")

_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z")
_SHARD = re.compile(r"[0-9a-f]{64}\.json\Z")

_MARKS_SQL = ("INSERT INTO mark_marks(subject, kind, value, meta_json, set_at, cleared_at, version) "
              "VALUES (?,?,?,?,?,?,1)")
_NOTES_SQL = ("INSERT INTO mark_notes(subject, subject_kind, subject_id, text, captured, captured_sha256, "
              "created_at, updated_at, noted_at, state, version) VALUES (?,?,?,?,?,?,?,?,?,'live',1)")
_PART_SQL = ("INSERT INTO mark_note_parts(note_id, seq, kind, authorship_source, text, source_refs_json) "
             "VALUES (?,?,?,?,?,?)")
_VIEW_SQL = ("INSERT INTO mark_views(view_id, root_kind, root_ref, render_spec_json, root_title, "
             "root_description, saved, saved_at, saved_device, last_opened_at, last_device, created_at, "
             "updated_at, cleared_at, version) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,NULL,1)")
_HISTORY_SQL = ("INSERT INTO mark_history(entity_kind, entity_id, action, version, operation_id, "
                "payload_json, recorded_at) VALUES (?,?,'import',?,?,?,?)")
_META_SQL = ("INSERT INTO mark_meta(key, value, updated_at) VALUES (?,?,?) "
             "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at")


@dataclass
class Prepared:
    """Every legacy row the import would write, validated and still in memory."""

    marks: list
    tag_defs: list
    notes: list
    views: list
    history: list
    meta: list
    counts: dict
    unmatched_defaulted_claude: list


class _LockFence:
    """Every retired W5-A flock, all held non-blocking from acquisition until after COMMIT."""

    def __init__(self, settings):
        lock_dir = Path(settings.lock_dir)
        paths = [Path(settings.mark_lock(name)) for name in MARK_NAMES]
        paths.append(Path(settings.item_favorites_lock))
        paths.append(lock_dir / "round-reads" / "since.json.lock")
        paths.append(lock_dir / "round-reads" / "since.lock")
        shards = Path(settings.app_marks_dir) / "round-reads"
        if shards.is_dir():
            for shard in shards.glob("*.json"):
                if shard.name != "since.json":
                    paths.append(lock_dir / "round-reads" / (shard.stem + ".lock"))
        self.paths = sorted({Path(path) for path in paths}, key=str)
        self._handles = []

    @staticmethod
    def _release(handles):
        for handle in reversed(handles):
            try:
                handle.close()
            except OSError:
                pass

    def __enter__(self):
        acquired = []
        try:
            for path in self.paths:
                path.parent.mkdir(parents=True, exist_ok=True)
                handle = path.open("a")
                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    handle.close()
                    raise MarkMigrationPendingError(f"legacy mark lock held: {path}") from None
                except BaseException:
                    handle.close()
                    raise
                acquired.append(handle)
        except BaseException:
            self._release(acquired)
            raise
        self._handles = acquired
        return self

    def __exit__(self, *exc_info):
        self._release(self._handles)
        self._handles = []
        return False


def _settings(library_dir=None, lock_dir=None):
    """The one settings loader with this call's explicit overrides."""
    settings = oc_history_settings.load()
    changes = {}
    if library_dir is not None:
        changes["library_dir"] = str(Path(library_dir).expanduser())
    if lock_dir is not None:
        changes["lock_dir"] = str(Path(lock_dir).expanduser())
    return replace(settings, **changes) if changes else settings


def _num(value):
    """One legacy epoch number, or None (booleans are not times)."""
    return float(value) if type(value) in (int, float) else None


def _text(value):
    return value if isinstance(value, str) else None


def _table_exists(store, name):
    return bool(store.read("SELECT name FROM sqlite_master WHERE type='table' AND name=?", (name,)))


def _migrated_at(store):
    if not _table_exists(store, "mark_meta"):
        return None
    rows = store.read("SELECT value FROM mark_meta WHERE key='migrated_at'")
    return rows[0]["value"] if rows else None


def _stored_summary(store):
    """(migrated_at, counts, unmatched) once the import recorded itself, else None."""
    value = _migrated_at(store)
    if not value:
        return None
    try:
        when = float(value)
    except (TypeError, ValueError):
        raise MarkParityError(f"mark_meta.migrated_at is not a number: {value!r}") from None
    counts, unmatched = {}, ()
    rows = store.read("SELECT value FROM mark_meta WHERE key='import_summary_json'")
    if rows:
        try:
            data = json.loads(rows[0]["value"])
        except (TypeError, ValueError):
            data = {}
        if isinstance(data, dict):
            counts = data.get("counts") if isinstance(data.get("counts"), dict) else {}
            found = data.get("unmatched_defaulted_claude")
            unmatched = tuple(item for item in found if isinstance(item, str)) if isinstance(found, list) else ()
    return when, counts, unmatched


# --------------------------------------------------------------------- reading the legacy documents

def _read_json(path: Path, *, required=False):
    """One legacy document; absent is None (unless required) and anything unparseable is a parity error."""
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        if required:
            raise MarkParityError(f"missing legacy mark source: {path}") from None
        return None
    except OSError as error:
        raise MarkParityError(f"legacy mark source cannot be read: {path}: {error}") from None
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as error:
        raise MarkParityError(f"legacy mark source does not parse: {path}: {error}") from None


def _object(value, where):
    if not isinstance(value, dict):
        raise MarkParityError(f"{where} is not a JSON object")
    return value


def _map(value, where):
    if value is None:
        return {}
    return _object(value, where)


def _canonical(wire, where):
    """The canonical subject of one legacy wire key; a malformed key is a parity error."""
    try:
        return to_canonical(wire)
    except MarkAddressError as error:
        raise MarkParityError(f"{where}: {error}") from None


def _parts(text):
    """The typed parts of one legacy note: a valid app-note-parts envelope, else Dan's single part."""
    if not text:
        return []
    spans = None
    try:
        from memory.note_parts import labelled
    except Exception:  # noqa: BLE001 — the decomposition is an optimisation, never a failure
        labelled = None
    if labelled is not None:
        try:
            spans = labelled(text)
        except Exception:  # noqa: BLE001 — an unreadable envelope is simply an unlabelled note
            spans = None
    if spans:
        return [{"kind": span["kind"], "authorship_source": "writer_structured",
                 "text": span["text"], "source_refs": []} for span in spans]
    return [{"kind": "dan", "authorship_source": "human_typed", "text": text, "source_refs": []}]


def _mark(subject, kind, value, meta, set_at, cleared_at, *, exact=True):
    return {"subject": subject, "kind": kind, "value": value, "meta": meta,
            "set_at": float(set_at), "cleared": cleared_at is not None,
            "cleared_at": cleared_at, "_exact": {"set_at"} if exact else set()}


def _note(subject_kind, subject_id, text, *, captured=None, captured_sha256=None,
          created_at=None, updated_at=None, noted_at=None, exact=()):
    subject = _note_subject(subject_kind, subject_id)
    return {"subject": subject, "subject_kind": subject_kind, "subject_id": subject_id, "text": text,
            "state": "live", "captured": captured, "captured_sha256": captured_sha256,
            "created_at": float(created_at), "updated_at": float(updated_at),
            "noted_at": float(noted_at) if noted_at is not None else None,
            "parts": _parts(text), "_exact": set(exact)}


def _note_subject(subject_kind, subject_id):
    prefix = {"turn": "turn:", "session": "session:", "view_saved": "view:",
              "view_recent": "view:", "program": "program:"}[subject_kind]
    return prefix + subject_id


def _render_spec(entry, root_kind, root_ref):
    selection = entry.get("selection")
    if isinstance(selection, dict) and isinstance(selection.get("value"), dict):
        return selection["value"]
    return {root_kind: root_ref}


# --------------------------------------------------------------------- the three-store name resolver

# @beacon[
#   id=opc-marks@session_name_sets,
#   slice_labels=opc-marks,
#   kind=ast,
#   comment=Read the bare-UUID backend sets for the three-store session-name resolver from meta_sessions, the host's Claude sessions plus typed Neon agy_sessions, and the archive's sessions, tolerantly; an unreadable store contributes no evidence.,
# ]
def _session_name_sets(store, settings):
    """Bare-UUID backend sets from meta_sessions, host.sqlite3 and archive.sqlite3, tolerantly."""
    claude, antigravity = set(), set()

    def absorb(value, backend=None):
        if not isinstance(value, str) or not value:
            return
        if value.startswith("agy-"):
            antigravity.add(value[len("agy-"):])
        elif value.startswith("cc-"):
            claude.add(value[len("cc-"):])
        elif backend == "antigravity":
            antigravity.add(value)
        elif backend == "claude":
            claude.add(value)

    if _table_exists(store, "meta_sessions"):
        try:
            for row in store.read("SELECT id, backend FROM meta_sessions"):
                absorb(row["id"], row["backend"] if "backend" in row.keys() else None)
        except sqlite3.Error:
            pass
    try:
        from claude_headless import host
        host_db = Path(host.STATE_ROOT) / "host.sqlite3"
    except Exception:  # noqa: BLE001 — a host that cannot import simply contributes no evidence
        host_db = None
    if host_db is not None and host_db.exists():
        try:
            with sqlite3.connect(f"{host_db.resolve().as_uri()}?mode=ro", uri=True) as db:
                for (sid,) in db.execute("SELECT sid FROM sessions"):
                    absorb(sid, "claude")
                for (host_uuid,) in db.execute("SELECT host_uuid FROM agy_sessions"):
                    absorb(host_uuid, "antigravity")
        except sqlite3.Error:
            pass
    archive = Path(settings.archive_path)
    if archive.exists():
        try:
            with sqlite3.connect(f"{archive.resolve().as_uri()}?mode=ro", uri=True) as db:
                for sid, backend in db.execute("SELECT id, backend FROM sessions"):
                    absorb(sid, backend)
        except sqlite3.Error:
            pass
    return claude, antigravity


def _resolve_name(core, claude, antigravity, unmatched, where):
    """One session-names key as a canonical subject, with the ambiguous and defaulted ledgers."""
    if core.startswith(("cc-", "agy-", "ses_")):
        subject = "session:" + core
        try:
            return validate_subject(subject)
        except MarkAddressError as error:
            raise MarkParityError(f"{where}: {error}") from None
    if not _UUID.fullmatch(core):
        raise MarkParityError(f"{where}: not a session name key: {core!r}")
    in_claude, in_antigravity = core in claude, core in antigravity
    if in_claude and in_antigravity:
        raise MarkParityError(f"ambiguous bare UUID {core} matches both claude and antigravity")
    if in_antigravity:
        return "session:agy-" + core
    if in_claude:
        return "session:cc-" + core
    unmatched.append(core)
    return "session:cc-" + core


# --------------------------------------------------------------------- preparing all eleven cohorts

def _prepare(store, settings, now):
    """Read, validate and body-verify every legacy cohort; nothing is written or moved."""
    app = Path(settings.app_marks_dir)
    root = Path(settings.library_dir)
    marks, tag_defs, notes, views, history = [], [], [], [], []
    unmatched = []

    # 1 · session-pins.json — active pins, then retained whole program entries.
    doc = _read_json(app / "session-pins.json")
    if doc is not None:
        doc = _object(doc, "session-pins.json")
        for section, cleared_at in (("pins", None), ("retained", now)):
            for wire, raw in _map(doc.get(section), f"session-pins.json.{section}").items():
                entry = _object(raw, f"session-pins.json.{section}.{wire}")
                subject = _canonical(wire, "session-pins.json")
                pinned_at = _num(entry.get("pinned_at"))
                set_at = pinned_at if pinned_at is not None else now
                meta = {"retained_keep": True} if (cleared_at is not None and entry.get("mark") == "keep") else {}
                marks.append(_mark(subject, "star", "", meta, set_at, cleared_at, exact=pinned_at is not None))
                if entry.get("mark") == "keep":
                    marks.append(_mark(subject, "keep", "", {}, set_at, cleared_at,
                                       exact=pinned_at is not None))

    # 2 · sidebar-showcase.json and 3 · program-bookmarks.json.
    for file_name, section, kind in (("sidebar-showcase.json", "showcase", "showcase"),
                                     ("program-bookmarks.json", "bookmarks", "bookmark")):
        doc = _read_json(app / file_name)
        if doc is None:
            continue
        doc = _object(doc, file_name)
        for wire, raw in _map(doc.get(section), f"{file_name}.{section}").items():
            entry = _object(raw, f"{file_name}.{section}.{wire}")
            subject = _canonical(wire, file_name)
            pinned_at = _num(entry.get("pinned_at"))
            marks.append(_mark(subject, kind, "", {}, pinned_at if pinned_at is not None else now, None,
                               exact=pinned_at is not None))

    # 4 · session-notes.json — non-empty notes only, as typed parts.
    doc = _read_json(app / "session-notes.json")
    if doc is not None:
        doc = _object(doc, "session-notes.json")
        for wire, raw in _map(doc.get("notes"), "session-notes.json.notes").items():
            entry = _object(raw, f"session-notes.json.notes.{wire}")
            text = entry.get("note")
            if not isinstance(text, str) or not text.strip():
                continue
            subject = _canonical(wire, "session-notes.json")
            pinned_at = _num(entry.get("pinned_at"))
            noted = _num(entry.get("noted"))
            notes.append(_note("session", subject[len("session:"):], text,
                               created_at=pinned_at if pinned_at is not None else now,
                               updated_at=noted if noted is not None else (pinned_at or now),
                               noted_at=noted,
                               exact=tuple(name for name, value in
                                           (("created_at", pinned_at), ("updated_at", noted if noted is not None
                                                                        else pinned_at))
                                           if value is not None)))

    # 5 · session-names.json — the three-store bare-UUID resolver.
    doc = _read_json(app / "session-names.json")
    names = _map(doc.get("names"), "session-names.json.names") if doc is not None else {}
    if names:
        claude, antigravity = _session_name_sets(store, settings)
        for core in sorted(names):
            entry = _object(names[core], f"session-names.json.names.{core}")
            subject = _resolve_name(str(core), claude, antigravity, unmatched, "session-names.json")
            value = entry.get("name")
            meta = ({"manager_session": entry["manager_session"]}
                    if entry.get("manager_session") else {})
            named_at = _num(entry.get("named_at"))
            marks.append(_mark(subject, "name", value if isinstance(value, str) else "", meta,
                               named_at if named_at is not None else now, None,
                               exact=named_at is not None))

    # 6 · view-saved.json + view-roots.json — one mark_views row per canonical (root_kind, root_ref).
    merged, order = {}, []

    def slot(root_kind, root_ref):
        key = (root_kind, root_ref)
        if key not in merged:
            merged[key] = {"view_id": legacy_view_id(root_kind, root_ref), "root_kind": root_kind,
                           "root_ref": root_ref, "render_spec": None, "root_title": None,
                           "root_description": None, "saved": False, "saved_at": None, "noted": None,
                           "saved_device": None, "last_opened_at": None, "last_device": None,
                           "created_at": None, "updated_at": None, "note_saved": "", "note_recent": ""}
            order.append(key)
        return merged[key]

    saved_doc = _read_json(app / "view-saved.json")
    if saved_doc is not None:
        saved_doc = _object(saved_doc, "view-saved.json")
        for raw_key, raw in _map(saved_doc.get("entries"), "view-saved.json.entries").items():
            entry = _object(raw, f"view-saved.json.entries.{raw_key}")
            root_kind, root_ref = parse_legacy_view_key(raw_key)
            record = slot(root_kind, root_ref)
            inner = entry.get("entries")
            first = inner[0] if isinstance(inner, list) and inner and isinstance(inner[0], dict) else {}
            record["saved"] = True
            record["saved_at"] = _num(entry.get("saved"))
            record["noted"] = _num(entry.get("noted"))
            record["saved_device"] = entry.get("device") if entry.get("device") in DEVICES else None
            record["root_title"] = _text(first.get("name"))
            record["root_description"] = _text(first.get("description"))
            record["render_spec"] = _render_spec(first, root_kind, root_ref)
            note_text = entry.get("note")
            record["note_saved"] = note_text if isinstance(note_text, str) else ""
            if record["created_at"] is None:
                record["created_at"] = record["saved_at"]
            history.append({"entity_kind": "view", "entity_id": record["view_id"], "version": 1,
                            "operation_id": None,
                            "payload": {"source": "view-saved", "entries": entry.get("entries"),
                                        "cursor": entry.get("cursor")}})

    roots_doc = _read_json(app / "view-roots.json")
    roots_limit = None
    if roots_doc is not None:
        roots_doc = _object(roots_doc, "view-roots.json")
        limit = roots_doc.get("limit")
        roots_limit = str(limit if type(limit) is int else 30)
        raw_roots = roots_doc.get("roots")
        if isinstance(raw_roots, dict):
            if raw_roots:
                raise MarkParityError("view-roots.json roots is a non-empty object, not a list")
            raw_roots = []
        elif raw_roots is None:
            raw_roots = []
        elif not isinstance(raw_roots, list):
            raise MarkParityError("view-roots.json roots is not a list")
        for index, raw in enumerate(raw_roots):
            root_entry = _object(raw, f"view-roots.json.roots[{index}]")
            raw_key = root_entry.get("key")
            if not isinstance(raw_key, str):
                raise MarkParityError(f"view-roots.json.roots[{index}] has no key")
            root_kind, root_ref = parse_legacy_view_key(raw_key)
            record = slot(root_kind, root_ref)
            inner = root_entry.get("entries")
            first = inner[0] if isinstance(inner, list) and inner and isinstance(inner[0], dict) else {}
            visited = _num(root_entry.get("visited"))
            record["last_opened_at"] = visited
            record["last_device"] = root_entry.get("device") if root_entry.get("device") in DEVICES else None
            if record["root_title"] is None:
                record["root_title"] = _text(first.get("name"))
            if record["root_description"] is None:
                record["root_description"] = _text(first.get("description"))
            if record["render_spec"] is None:
                record["render_spec"] = _render_spec(first, root_kind, root_ref)
            note_text = root_entry.get("note")
            record["note_recent"] = note_text if isinstance(note_text, str) else ""
            if record["created_at"] is None:
                record["created_at"] = _num(root_entry.get("created")) or visited
            history.append({"entity_kind": "view", "entity_id": record["view_id"], "version": 1,
                            "operation_id": None,
                            "payload": {"source": "view-roots", "entries": root_entry.get("entries"),
                                        "cursor": root_entry.get("cursor")}})

    for key in order:
        record = merged[key]
        created_at = record["created_at"] if record["created_at"] is not None else now
        stamps = [value for value in (record["saved_at"], record["last_opened_at"]) if value is not None]
        record["created_at"] = created_at
        record["updated_at"] = max(stamps) if stamps else created_at
        record["render_spec"] = record["render_spec"] if record["render_spec"] is not None else {
            record["root_kind"]: record["root_ref"]}
        views.append(record)
        if record["note_saved"]:
            saved_at, noted = record["saved_at"], record["noted"]
            fallback = saved_at if saved_at is not None else created_at
            stamps = tuple(name for name, value in
                           (("created_at", saved_at), ("updated_at", noted if noted is not None else saved_at))
                           if value is not None)
            if noted is not None:
                stamps += ("noted_at",)
            notes.append(_note("view_saved", record["view_id"], record["note_saved"],
                               created_at=fallback,
                               updated_at=noted if noted is not None else fallback,
                               noted_at=noted, exact=stamps))
        if record["note_recent"]:
            recent_root = next((raw for raw in (roots_doc or {}).get("roots") or []
                                if isinstance(raw, dict) and isinstance(raw.get("key"), str)
                                and parse_legacy_view_key(raw["key"]) == (record["root_kind"],
                                                                          record["root_ref"])), {})
            noted = _num(recent_root.get("noted"))
            created = _num(recent_root.get("created")) or record["created_at"]
            notes.append(_note("view_recent", record["view_id"], record["note_recent"],
                               created_at=created, updated_at=noted if noted is not None else created,
                               noted_at=noted,
                               exact=tuple(name for name, value in (("created_at", _num(recent_root.get("created"))),
                                                                    ("updated_at", noted))
                                           if value is not None)))

    view_ids = {view["view_id"] for view in views}

    # 7 · item-tags.json — tag definitions, item assignments and remapped saved-view assignments.
    doc = _read_json(app / "item-tags.json")
    if doc is not None:
        doc = _object(doc, "item-tags.json")
        for key, raw in _map(doc.get("entries"), "item-tags.json.entries").items():
            entry = _object(raw, f"item-tags.json.entries.{key}")
            if key.startswith("tag:"):
                tag_id = key[len("tag:"):]
                if not re.fullmatch(r"[a-z0-9]{4,24}", tag_id):
                    raise MarkParityError(f"item-tags.json: not a tag id: {tag_id!r}")
                name = entry.get("name")
                color = entry.get("color")
                if not isinstance(name, str) or not 1 <= len(name) <= 40:
                    raise MarkParityError(f"item-tags.json: tag {tag_id!r} has no usable name")
                if color not in ("gray", "blue", "green", "amber", "red", "purple", "teal", "pink",
                                 "orange", "cyan"):
                    raise MarkParityError(f"item-tags.json: tag {tag_id!r} has no usable colour")
                created = _num(entry.get("created"))
                tag_defs.append({"tag_id": tag_id, "name": name, "color": color,
                                 "created_at": created if created is not None else now})
            elif key.startswith("item:"):
                subject = _canonical(key, "item-tags.json")
                for tag_id in _tag_list(entry, key):
                    marks.append(_mark(subject, "tag", tag_id, {}, now, None, exact=False))
            elif key.startswith("view:"):
                root_kind, root_ref = parse_legacy_view_key(key)
                view_id = legacy_view_id(root_kind, root_ref)
                if view_id not in view_ids:
                    raise MarkParityError(f"item-tags.json view key has no imported view: {key}")
                for tag_id in _tag_list(entry, key):
                    marks.append(_mark("view:" + view_id, "tag", tag_id, {}, now, None, exact=False))
            else:
                raise MarkParityError(f"item-tags.json: not an item-tags key: {key!r}")

    # 8 · model-choices.json.
    doc = _read_json(app / "model-choices.json")
    if doc is not None:
        doc = _object(doc, "model-choices.json")
        for key, raw in _map(doc.get("entries"), "model-choices.json.entries").items():
            entry = _object(raw, f"model-choices.json.entries.{key}")
            subject = _canonical(key, "model-choices.json")
            used_at = _num(entry.get("usedAt"))
            variant = entry.get("variant")
            meta = {"pinned": bool(entry.get("pinned")), "used_at": used_at,
                    "variant": variant if isinstance(variant, str) else None}
            marks.append(_mark(subject, "model", variant if isinstance(variant, str) else "", meta,
                               used_at if used_at is not None else now, None, exact=used_at is not None))

    # 9 · round-reads/since.json and every shard.
    folder = app / "round-reads"
    meta_rows = []
    since_doc = _read_json(folder / "since.json")
    if since_doc is not None:
        since_doc = _object(since_doc, "round-reads/since.json")
        since = _num(since_doc.get("since"))
        if since is not None:
            meta_rows.append(("round_reads_since", str(since)))
    if folder.is_dir():
        for shard in sorted(folder.glob("*.json"), key=lambda item: item.name):
            if shard.name == "since.json":
                continue
            if not _SHARD.fullmatch(shard.name):
                continue
            document = _object(_read_json(shard, required=True), f"round-reads/{shard.name}")
            session = document.get("session")
            if (not isinstance(session, str)
                    or hashlib.sha256(session.encode("utf-8")).hexdigest() != shard.stem):
                raise MarkParityError(f"round-reads/{shard.name}: its session does not name this shard")
            for item_key, value in _map(document.get("reads"), f"round-reads/{shard.name}.reads").items():
                entry = _object(value, f"round-reads/{shard.name}.reads.{item_key}")
                read, at = entry.get("read"), _num(entry.get("at"))
                if type(read) is not bool or at is None:
                    raise MarkParityError(f"round-reads/{shard.name}: {item_key} is not {{read, at}}")
                marks.append(_mark(_canonical(item_key, f"round-reads/{shard.name}"),
                                   "read", "1" if read else "0", {}, at, None))

    # 10 · item-favorites/index.json plus every captured body.
    favorites = root / ARCHIVE_ITEM_FAVORITES
    index = _read_json(favorites / "index.json")
    if index is not None:
        index = _object(index, "item-favorites/index.json")
        for section, cleared_at in (("stars", None), ("retained", now)):
            for wire, raw in _map(index.get(section), f"item-favorites/index.json.{section}").items():
                entry = _object(raw, f"item-favorites/index.json.{section}.{wire}")
                subject = _canonical(wire, "item-favorites/index.json")
                body = _object(entry.get("body"), f"item-favorites/index.json.{wire}.body")
                captured, digest = _body_text(favorites, wire, body)
                pinned_at = _num(entry.get("pinned_at"))
                set_at = pinned_at if pinned_at is not None else now
                noted = _num(entry.get("noted"))
                meta = {key: value for key, value in entry.items()
                        if key not in ("note", "noted", "pinned_at")}
                marks.append(_mark(subject, "star", "", meta, set_at, cleared_at,
                                   exact=pinned_at is not None))
                note_text = entry.get("note")
                notes.append(_note("turn", subject[len("turn:"):],
                                   note_text if isinstance(note_text, str) else "",
                                   captured=captured, captured_sha256=digest,
                                   created_at=set_at,
                                   updated_at=noted if noted is not None else set_at,
                                   noted_at=noted,
                                   exact=tuple(name for name, value in
                                               (("created_at", pinned_at), ("updated_at", noted))
                                               if value is not None)))

    # 11 · app-marks/recovery/**/*.json — imported note evidence with remapped entity keys.
    recovery = app / "recovery"
    if recovery.is_dir():
        for path in sorted(recovery.rglob("*.json"), key=lambda item: item.as_posix()):
            document = _object(_read_json(path, required=True), f"{path}")
            kind, entity_key = document.get("kind"), document.get("entityKey")
            if not isinstance(kind, str) or not isinstance(entity_key, str):
                raise MarkParityError(f"{path}: recovery evidence has no kind or entityKey")
            if kind in ("view-saved", "view-roots"):
                root_kind, root_ref = parse_legacy_view_key(entity_key)
                view_id = legacy_view_id(root_kind, root_ref)
                entity_id = ("view_saved:" if kind == "view-saved" else "view_recent:") + view_id
            elif kind in ("session", "item"):
                try:
                    entity_id = to_canonical(entity_key)
                except MarkAddressError as error:
                    raise MarkParityError(f"{path}: {error}") from None
            else:
                raise MarkParityError(f"{path}: unknown recovery kind {kind!r}")
            operation_id = document.get("operationId")
            history.append({"entity_kind": "note", "entity_id": entity_id, "version": 0,
                            "operation_id": operation_id if isinstance(operation_id, str) else None,
                            "payload": document})

    counts = {"marks": len(marks), "tag_defs": len(tag_defs), "notes": len(notes),
              "note_parts": sum(len(note["parts"]) for note in notes), "views": len(views),
              "history": len(history)}
    if roots_limit is not None:
        meta_rows.append(("view_roots_limit", roots_limit))
    return Prepared(marks=marks, tag_defs=tag_defs, notes=notes, views=views, history=history,
                    meta=meta_rows, counts=counts, unmatched_defaulted_claude=unmatched)


def _tag_list(entry, key):
    tags = entry.get("tags")
    if not isinstance(tags, list) or any(not isinstance(tag, str) or not tag for tag in tags):
        raise MarkParityError(f"item-tags.json: {key} tags is not a list of ids")
    return tags


def _body_text(favorites: Path, wire, body):
    """The exact captured body bytes and their SHA-256, from the file or its hash-matched unreadable copy.

    A legacy entry names its body either ``bodies/<name>`` (the pinned fixture shape) or a bare
    ``<name>`` under ``bodies/`` (the baseline item_stars writer); both resolve, and a traversal or
    absolute path is refused before any file is touched.
    """
    name = body.get("file")
    expected = body.get("sha256")
    if not isinstance(name, str) or not isinstance(expected, str):
        raise MarkParityError(f"item-favorites: {wire} has no body file and sha256")
    relative = Path(name)
    if not name or relative.is_absolute() or ".." in relative.parts:
        raise MarkParityError(f"item-favorites: {wire} has an unsafe body file: {name!r}")
    candidates = [favorites / name, favorites / "bodies" / name]
    for candidate in (favorites / "bodies").glob(relative.name + ".unreadable-*"):
        candidates.append(candidate)
    for candidate in candidates:
        try:
            raw = candidate.read_bytes()
        except OSError:
            continue
        if hashlib.sha256(raw).hexdigest() != expected:
            continue
        try:
            return raw.decode("utf-8"), expected
        except UnicodeDecodeError:
            raise MarkParityError(f"body parity SHA-256 mismatch for {wire}: body is not UTF-8") from None
    raise MarkParityError(f"body parity SHA-256 mismatch for {wire}")


# --------------------------------------------------------------------- the one-time import

# @beacon[
#   id=opc-marks@import_legacy,
#   slice_labels=opc-marks,
#   kind=ast,
#   comment=The one-time idempotent JSON import: every legacy W5-A flock held non-blocking through one Store.write("mark") BEGIN IMMEDIATE ... COMMIT, all eleven cohorts validated and body-SHA-verified in memory first, version 1 rows and migrated_at/import_summary/view_roots_limit/round_reads_since/rev counters committed atomically, and a rerun a zero-write already_migrated no-op.,
# ]
def import_legacy(store, *, library_dir=None, lock_dir=None, dry_run=False, archive_legacy_files=False,
                  clock=time.time):
    """Import every retired W5-A JSON store exactly once; reruns answer already_migrated with no writes."""
    settings = _settings(library_dir, lock_dir)
    when = float(clock())
    stored = _stored_summary(store)
    if stored is not None:
        migrated_at, counts, unmatched = stored
        return ImportSummary(already_migrated=True, migrated_at=migrated_at, counts=counts,
                             unmatched_defaulted_claude=unmatched, dry_run=dry_run)
    if dry_run:
        prepared = _prepare(store, settings, when)
        return ImportSummary(already_migrated=False, migrated_at=when, counts=prepared.counts,
                             unmatched_defaulted_claude=tuple(prepared.unmatched_defaulted_claude),
                             dry_run=True)
    with _LockFence(settings):
        if not _table_exists(store, "mark_meta"):
            ensure_schema(store)
        stored = _stored_summary(store)
        if stored is not None:
            migrated_at, counts, unmatched = stored
            return ImportSummary(already_migrated=True, migrated_at=migrated_at, counts=counts,
                                 unmatched_defaulted_claude=unmatched, dry_run=False)
        prepared = _prepare(store, settings, when)
        with store.write("mark") as tx:
            for tag in prepared.tag_defs:
                tx.execute(
                    "INSERT INTO mark_tag_defs(tag_id, name, color, created_at, updated_at, cleared_at, "
                    "version) VALUES (?,?,?,?,?,NULL,1)",
                    (tag["tag_id"], tag["name"], tag["color"], tag["created_at"], tag["created_at"]))
            for mark in prepared.marks:
                tx.execute(_MARKS_SQL, (mark["subject"], mark["kind"], mark["value"],
                                        json.dumps(mark["meta"], ensure_ascii=False),
                                        mark["set_at"], mark["cleared_at"]))
            for note in prepared.notes:
                cursor = tx.execute(_NOTES_SQL, (
                    note["subject"], note["subject_kind"], note["subject_id"], note["text"],
                    note["captured"], note["captured_sha256"], note["created_at"], note["updated_at"],
                    note["noted_at"]))
                note_id = int(cursor.lastrowid)
                for seq, part in enumerate(note["parts"]):
                    tx.execute(_PART_SQL, (note_id, seq, part["kind"], part["authorship_source"],
                                           part["text"], json.dumps(part["source_refs"])))
            for view in prepared.views:
                tx.execute(_VIEW_SQL, (
                    view["view_id"], view["root_kind"], view["root_ref"],
                    json.dumps(view["render_spec"], ensure_ascii=False), view["root_title"],
                    view["root_description"], 1 if view["saved"] else 0, view["saved_at"],
                    view["saved_device"], view["last_opened_at"], view["last_device"],
                    view["created_at"], view["updated_at"]))
            for record in prepared.history:
                tx.execute(_HISTORY_SQL, (
                    record["entity_kind"], record["entity_id"], record["version"],
                    record["operation_id"], json.dumps(record["payload"], ensure_ascii=False), when))
            for key, value in prepared.meta:
                tx.execute(_META_SQL, (key, value, when))
            for kind in HTTP_KINDS:
                tx.execute(_META_SQL, (f"rev:{kind}", "1", when))
            tx.execute(_META_SQL, ("migrated_at", str(when), when))
            tx.execute(_META_SQL, ("import_summary_json", json.dumps(
                {"counts": prepared.counts,
                 "unmatched_defaulted_claude": prepared.unmatched_defaulted_claude,
                 "migrated_at": when}, ensure_ascii=False), when))
    if archive_legacy_files:
        archive_legacy(store, library_dir=settings.library_dir)
    return ImportSummary(already_migrated=False, migrated_at=when, counts=prepared.counts,
                         unmatched_defaulted_claude=tuple(prepared.unmatched_defaulted_claude),
                         dry_run=False)


# --------------------------------------------------------------------- the read-only parity verifier

# @beacon[
#   id=opc-marks@verify_parity,
#   slice_labels=opc-marks,
#   kind=ast,
#   comment=Strictly read-only value-by-value comparison of every legacy W5-A family against mark_*: counts, subjects, active/cleared and retained_keep states, metas, note texts and parts, captured SHA-256, merged views and the root limit, round-reads values, imported history and recovery operation ids, plus a bare-UUID scan of every subject.,
# ]
def verify_parity(store, *, library_dir=None):
    """Compare the Library's eleven legacy stores to mark_* and report every mismatch."""
    settings = _settings(library_dir, None)
    if not _migrated_at(store) or not _table_exists(store, "mark_marks"):
        return ParityReport(ok=False, mismatches=(
            "mismatch · mark migration has not run (migrated_at is unset)",), counts={})
    prepared = _prepare(store, settings, time.time())
    actual = {
        "marks": [dict(row) for row in store.read("SELECT * FROM mark_marks ORDER BY id")],
        "tag_defs": [dict(row) for row in store.read("SELECT * FROM mark_tag_defs ORDER BY tag_id")],
        "notes": [dict(row) for row in store.read("SELECT * FROM mark_notes ORDER BY id")],
        "parts": [dict(row) for row in store.read("SELECT * FROM mark_note_parts ORDER BY note_id, seq")],
        "views": [dict(row) for row in store.read("SELECT * FROM mark_views ORDER BY view_id")],
        "history": [dict(row) for row in store.read(
            "SELECT * FROM mark_history WHERE action='import' ORDER BY id")],
        "meta": {row["key"]: row["value"] for row in store.read("SELECT key, value FROM mark_meta")},
    }
    mismatches = _compare(prepared, actual)
    counts = {name: (len(actual[name]) if isinstance(actual[name], list) else len(actual[name]))
              for name in ("marks", "tag_defs", "notes", "parts", "views", "history")}
    counts.update({f"legacy_{name}": value for name, value in prepared.counts.items()})
    return ParityReport(ok=not mismatches, mismatches=tuple(mismatches), counts=counts)


def _compare(prepared, actual):
    """Every value of every family, compared; a short readable mismatch per difference."""
    out = []

    expected = {(row["subject"], row["kind"], row["value"]): row for row in prepared.marks}
    found = {(row["subject"], row["kind"], row["value"]): row for row in actual["marks"]}
    for key in sorted(set(expected) | set(found)):
        if key not in found:
            out.append(f"mismatch · mark {key[0]} {key[1]}: missing from mark_marks")
            continue
        if key not in expected:
            out.append(f"mismatch · mark {key[0]} {key[1]}: present with no legacy source")
            continue
        want, have = expected[key], found[key]
        if want["meta"] != json.loads(have["meta_json"]):
            out.append(f"mismatch · mark {key[0]} {key[1]}: meta differs")
        if want["cleared"] != (have["cleared_at"] is not None):
            out.append(f"mismatch · mark {key[0]} {key[1]}: cleared state differs")
        if "set_at" in want["_exact"] and float(have["set_at"]) != want["set_at"]:
            out.append(f"mismatch · mark {key[0]} {key[1]}: set_at differs")
    if len(expected) != len(found):
        out.append(f"mismatch · mark count: expected {len(expected)}, found {len(found)}")

    expected = {row["tag_id"]: row for row in prepared.tag_defs}
    found = {row["tag_id"]: row for row in actual["tag_defs"]}
    for tag_id in sorted(set(expected) | set(found)):
        if tag_id not in found or tag_id not in expected:
            out.append(f"mismatch · tag definition {tag_id}: present on one side only")
            continue
        if (expected[tag_id]["name"], expected[tag_id]["color"]) != (found[tag_id]["name"],
                                                                    found[tag_id]["color"]):
            out.append(f"mismatch · tag definition {tag_id}: name or colour differs")

    parts = {}
    for part in actual["parts"]:
        parts.setdefault(part["note_id"], []).append(part)
    expected = {(row["subject_kind"], row["subject_id"]): row for row in prepared.notes}
    found = {(row["subject_kind"], row["subject_id"]): row for row in actual["notes"]}
    for key in sorted(set(expected) | set(found)):
        if key not in found:
            out.append(f"mismatch · note {key[0]}:{key[1]}: missing from mark_notes")
            continue
        if key not in expected:
            out.append(f"mismatch · note {key[0]}:{key[1]}: present with no legacy source")
            continue
        want, have = expected[key], found[key]
        for field in ("text", "state", "captured", "captured_sha256"):
            if want[field] != have[field]:
                out.append(f"mismatch · note {key[0]}:{key[1]}: {field} differs")
        for field in ("created_at", "updated_at", "noted_at"):
            if field in want["_exact"]:
                have_value = have[field] if have[field] is None else float(have[field])
                if have_value != want[field]:
                    out.append(f"mismatch · note {key[0]}:{key[1]}: {field} differs")
        want_parts = [(part["kind"], part["authorship_source"], part["text"]) for part in want["parts"]]
        have_parts = [(part["kind"], part["authorship_source"], part["text"])
                      for part in parts.get(have["id"], [])]
        if want_parts != have_parts:
            out.append(f"mismatch · note {key[0]}:{key[1]}: note parts differ")
    if len(expected) != len(found):
        out.append(f"mismatch · note count: expected {len(expected)}, found {len(found)}")

    expected = {row["view_id"]: row for row in prepared.views}
    found = {row["view_id"]: row for row in actual["views"]}
    for view_id in sorted(set(expected) | set(found)):
        if view_id not in found:
            out.append(f"mismatch · view {view_id}: missing from mark_views")
            continue
        if view_id not in expected:
            out.append(f"mismatch · view {view_id}: present with no legacy source")
            continue
        want, have = expected[view_id], found[view_id]
        for field in ("root_kind", "root_ref", "root_title", "root_description",
                      "saved_device", "last_device"):
            if want[field] != have[field]:
                out.append(f"mismatch · view {view_id}: {field} differs")
        if want["render_spec"] != json.loads(have["render_spec_json"]):
            out.append(f"mismatch · view {view_id}: render_spec differs")
        if want["saved"] != bool(have["saved"]):
            out.append(f"mismatch · view {view_id}: saved differs")
        for field in ("saved_at", "last_opened_at"):
            have_value = have[field] if have[field] is None else float(have[field])
            if want[field] != have_value:
                out.append(f"mismatch · view {view_id}: {field} differs")
    if len(expected) != len(found):
        out.append(f"mismatch · view count: expected {len(expected)}, found {len(found)}")

    expected = {(row["entity_kind"], row["entity_id"], row["version"], row["operation_id"])
                for row in prepared.history}
    found = {(row["entity_kind"], row["entity_id"], int(row["version"]), row["operation_id"])
             for row in actual["history"]}
    for key in sorted(set(expected) - set(found), key=repr):
        out.append(f"mismatch · imported history {key[0]} {key[1]}: missing")
    for key in sorted(set(found) - set(expected), key=repr):
        out.append(f"mismatch · imported history {key[0]} {key[1]}: present with no legacy source")

    if not actual["meta"].get("migrated_at"):
        out.append("mismatch · mark_meta.migrated_at is unset")
    for key, value in prepared.meta:
        if actual["meta"].get(key) != value:
            out.append(f"mismatch · mark_meta.{key}: expected {value!r}, found "
                       f"{actual['meta'].get(key)!r}")

    seen = set()
    for row in actual["marks"]:
        subject = row["subject"]
        if subject in seen:
            continue
        seen.add(subject)
        try:
            validate_subject(subject)
        except MarkAddressError:
            out.append(f"mismatch · bare or malformed subject in mark_marks: {subject!r}")
    seen = set()
    for row in actual["notes"]:
        subject = row["subject"]
        if subject in seen:
            continue
        seen.add(subject)
        try:
            validate_subject(subject)
        except MarkAddressError:
            out.append(f"mismatch · bare or malformed subject in mark_notes: {subject!r}")
    return out


# --------------------------------------------------------------------- the allowlisted legacy archive

def archive_legacy(store, *, library_dir=None):
    """Move only the eleven retired W5-A paths aside, after a clean parity; never W4-B or launch data."""
    settings = _settings(library_dir, None)
    root = Path(settings.library_dir)
    app = Path(settings.app_marks_dir)
    destination = root / ARCHIVE_DIR_NAME
    present = [app / name for name in ARCHIVE_APP_MARKS if (app / name).exists()]
    favorites = root / ARCHIVE_ITEM_FAVORITES
    if favorites.exists():
        present.append(favorites)
    if not present:
        return {"archived": [], "already_archived": True, "archive_dir": str(destination)}
    if not _migrated_at(store):
        raise MarkMigrationPendingError("mark migration pending; run oc.sh room mark import-legacy")
    report = verify_parity(store, library_dir=settings.library_dir)
    if not report.ok:
        raise MarkParityError("parity mismatch: " + "; ".join(report.mismatches[:5]))
    archived = []
    for path in present:
        relative = path.relative_to(root)
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(path), str(target))
        archived.append(relative.as_posix())
    return {"archived": archived, "already_archived": False, "archive_dir": str(destination)}
