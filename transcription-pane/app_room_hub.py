"""The Manager App's sole engine reader: short serialized reads and immutable RAM publications.

No reader survives a lap or a named read. Observers run outside the I/O lock and may
only consume publications; callers cannot supply arbitrary read callbacks.
"""
from __future__ import annotations

from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import InitVar, asdict, dataclass, field, fields
import hashlib
import json
import logging
from pathlib import Path
import re
import threading
import time
from types import MappingProxyType

import pane_room
from engine.mark import MarkStore
from engine.meta import Meta
from engine.prog import ProgRecords
from engine.prog.boom import Boom, BoomAnswerError, BoomNotMigrated
from engine.prog.cards import CardsStore
from engine.room import PROGRAM_CARD_EVENT_KINDS, SESSION_EVENT_KINDS, Room
from engine.store import MARK_EVENT_KINDS, StaleBuildError, Store, default_path

CARD_DETAIL_EVENT_KINDS = ("prog.card_changed", "prog.owed_changed", "prog.report_changed", "prog.row_changed")
HUB_EVENT_KINDS = tuple(dict.fromkeys((
    *SESSION_EVENT_KINDS, *PROGRAM_CARD_EVENT_KINDS, *CARD_DETAIL_EVENT_KINDS, *MARK_EVENT_KINDS
)))
_LOG = logging.getLogger(__name__)


# @beacon[
#   id=opc-pane@freeze,
#   slice_labels=opc-pane,opc-programs,opc-room-api,
#   kind=ast,
#   comment=Detach new snapshot containers while reusing identity-matched immutable subtrees from the previous owned publication; never trust an arbitrary mapping proxy as an owned frozen value.,
# ]
def freeze(value, previous=None):
    """Copy new containers; ``previous`` is a subtree of an already frozen publication.

    Only object identity permits reuse. A caller's mapping proxy can still wrap a
    mutable dictionary, so its type alone is never proof that it can be shared.
    """
    if value is previous:
        return value
    if isinstance(value, Mapping):
        prior = previous if isinstance(previous, Mapping) else {}
        return MappingProxyType({k: freeze(v, prior.get(k)) for k, v in value.items()})
    if isinstance(value, (tuple, list)):
        prior = previous if isinstance(previous, tuple) else ()
        return tuple(freeze(v, prior[i] if i < len(prior) else None) for i, v in enumerate(value))
    if isinstance(value, (set, frozenset)):
        return frozenset(freeze(v) for v in value)
    return value


def thaw(value):
    """Produce ordinary JSON containers without lending out snapshot storage."""
    if isinstance(value, Mapping):
        return {k: thaw(v) for k, v in value.items()}
    if isinstance(value, (tuple, list, set, frozenset)):
        return [thaw(v) for v in value]
    return value


@dataclass(frozen=True)
class MarkKindSnapshot:
    revision: str = "0"
    entries: Mapping = field(default_factory=dict)
    data: Mapping = field(default_factory=dict)

    def __post_init__(self):
        object.__setattr__(self, "entries", freeze(self.entries))
        object.__setattr__(self, "data", freeze(self.data))


@dataclass(frozen=True)
class HubSnapshot:
    status: str = "unavailable"
    reasons: tuple = ("the Hub has not read the engine yet",)
    cursor: int = 0
    witness: tuple | None = None
    as_of: float = 0.0
    sessions_by_id: Mapping = field(default_factory=dict)
    engine_rows_by_id: Mapping = field(default_factory=dict)
    engine_writer: Mapping = field(default_factory=dict)
    coverage: Mapping = field(default_factory=dict)
    programs_by_handle: Mapping = field(default_factory=dict)
    cards_by_program: Mapping = field(default_factory=dict)
    marks: Mapping = field(default_factory=dict)
    seals_latest: Mapping = field(default_factory=dict)
    pauses_by_program: Mapping = field(default_factory=dict)
    primary_holder: Mapping | None = None
    marks_migrated: bool = False
    prog_migrated: bool = False
    cards_migrated: bool = False
    seal_queue: Mapping = field(default_factory=dict)
    placements: Mapping = field(default_factory=dict)
    program_names: Mapping = field(default_factory=dict)
    previous: InitVar[HubSnapshot | None] = None

    def __post_init__(self, previous):
        for f in fields(self):
            prior = getattr(previous, f.name) if previous is not None else None
            object.__setattr__(self, f.name, freeze(getattr(self, f.name), prior))


class HubUnavailableError(RuntimeError):
    code = "hub_unavailable"

    def __init__(self, message="engine room unavailable", *, committed_event_id=None):
        super().__init__(message)
        self.committed_event_id = committed_event_id


class HubRefreshTimeout(HubUnavailableError):
    code = "hub_refresh_timeout"


class HubReentrancyError(RuntimeError):
    """Same-thread Hub I/O reentry is a caller error, not a deadlock."""


def _answer(ans, *, listing=False, allow_missing=False):
    """Reject unusable Room envelopes, including stale coverage carried with ok=True."""
    if (isinstance(ans, dict) and (ans.get("error") or {}).get("code") == "unknown_coverage"
            and (ans.get("coverage") or {}).get("store") == "stale_build"):
        raise HubUnavailableError(f"Room could not answer: {ans['error']}")
    if not isinstance(ans, dict) or not ans.get("ok") or (listing and not pane_room.drain_ok(ans)):
        error = ans.get("error") if isinstance(ans, dict) else None
        if allow_missing and isinstance(error, dict) and error.get("code") == "not_found":
            return ans
        raise HubUnavailableError(f"Room could not answer: {error or 'invalid read envelope'}")
    return ans


def _core(handle):
    return str(handle).removeprefix("program:").removeprefix("[ap:").removesuffix("]")


# @beacon[
#   id=opc-pane@AppRoomHub,
#   slice_labels=opc-pane,opc-programs,opc-room-api,opc-marks,
#   kind=ast,
#   comment=The sole Manager App engine reader: one daemon and non-reentrant I/O lock; one short shared Store per lap with breaking reader floors enforced before domain SQL, fail-closed Room envelopes and paged cold reads, per-entity event patches and immutable RAM publications that reuse unchanged owned subtrees instead of recursively copying the inventory each lap. Demand-driven health, closed named reads, read-your-own-write receipts and zero idle engine FDs remain; Boom metadata uses one shared snapshot and the indexed reader while body/cut/question verification runs after the reader and I/O lock close.,
# ]
class AppRoomHub:
    """Own the App's SQLite read boundary, never its mutators or host IPC."""

    def __init__(self, path=None, *, cards=None, clock=time.time, interval=1.0):
        self.path = Path(path) if path is not None else default_path()
        self.clock, self.interval, self.cards = clock, interval, cards
        self._io_lock = threading.Lock()
        self._in_hub_io = threading.local()
        self._condition = threading.Condition()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread = None
        self._snapshot = HubSnapshot()
        self._publication = 0
        self._callbacks = ()
        self._raw_marks = None
        self._health = None
        self._force_cards_reload = False

    def snapshot(self):
        """An atomic pointer read; HTTP readers never acquire the I/O lock."""
        return self._snapshot

    def require_ready(self):
        shot = self.snapshot()
        if shot.status != "ready":
            raise HubUnavailableError("; ".join(shot.reasons))
        return shot

    def on_snapshot(self, callback):
        """Register a RAM-only notification, called after the reader has closed."""
        with self._condition:
            self._callbacks = (*self._callbacks, callback)
        def unsubscribe():
            with self._condition:
                self._callbacks = tuple(cb for cb in self._callbacks if cb is not callback)
        return unsubscribe

    def start(self):
        with self._condition:
            if self._thread is None or not self._thread.is_alive():
                self._stop.clear()
                self._thread = threading.Thread(target=self._loop, name="app-room-hub", daemon=True)
                self._thread.start()
        return self

    def stop(self, timeout=5.0):
        self._stop.set()
        self._wake.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout)

    def _loop(self):
        while not self._stop.is_set():
            self._wake.clear()
            self._lap()
            self._wake.wait(self.interval)

    @contextmanager
    def _io(self):
        """Yield one strict reader; preserve stale-build refusals before any domain read."""
        if getattr(self._in_hub_io, "active", False):
            raise HubReentrancyError("a Hub read reentered the same thread's I/O lock")
        with self._io_lock:
            self._in_hub_io.active = True
            store = None
            try:
                store = Store.reader(self.path, raise_on_stale=True)
                with store.table_census():
                    yield store
            except (StaleBuildError, BoomAnswerError, BoomNotMigrated):
                # Preserve typed failures for the server and Bridge's HTTP mappings.
                raise
            except pane_room.ROOM_READ_ERRORS as error:
                raise HubUnavailableError(f"engine room unavailable: {error}") from error
            finally:
                try:
                    if store is not None:
                        store.close()
                finally:
                    self._in_hub_io.active = False

    def _publish(self, shot):
        with self._condition:
            self._snapshot = shot
            self._publication += 1
            callbacks = self._callbacks
            self._condition.notify_all()
        for callback in callbacks:
            try:
                callback(shot)
            except Exception:
                _LOG.exception("Hub snapshot observer failed")

    @staticmethod
    def _drain(room, method, *, page_size=2000, maximum=None, **kwargs):
        """Validate every page, including missing and repeated continuation cursors."""
        rows, cursor, seen = [], None, set()
        while True:
            count = page_size if maximum is None else min(page_size, maximum - len(rows))
            if count <= 0:
                return rows
            ans = _answer(getattr(room, method)(limit=count, cursor=cursor, **kwargs), listing=True)
            rows.extend(ans["items"][:count])
            if not ans.get("has_more"):
                return rows
            nxt = ans.get("next_cursor")
            if not nxt or nxt == cursor or nxt in seen:
                raise HubUnavailableError(f"Room {method} repeated or omitted a continuation cursor")
            seen.add(nxt)
            cursor = nxt

    def _witness(self, room):
        stat = self.path.stat()
        # Meta's keeper-owned index identity changes when an index is rebuilt even
        # when the database retains its inode; no PRAGMA data_version side channel.
        keeper = _answer(room.keeper())["data"]
        return stat.st_ino, stat.st_dev, keeper["store_identity"]

    def _lap(self):
        """Build privately, close unconditionally, then publish or discard the whole lap."""
        try:
            with self._io() as store, store.read_snapshot():
                room, marks = Room(store), MarkStore(store, clock=self.clock)
                witness = self._witness(room)
                old = self.snapshot()
                head = _answer(room.changes(since=0, limit=1))["data"]["head"]
                cold = old.status != "ready" or old.witness != witness or self._raw_marks is None or head < old.cursor
                events, cursor = [], old.cursor
                if not cold:
                    seen = set()
                    while True:
                        ans = _answer(room.changes(since=cursor, limit=500, kinds=HUB_EVENT_KINDS), listing=True)
                        if ans["data"].get("reset"):
                            cold = True
                            break
                        events.extend(ans["items"])
                        nxt = int(ans.get("next_cursor") or ans["data"]["head"])
                        if not ans.get("has_more"):
                            cursor = nxt
                            break
                        if nxt <= cursor or nxt in seen:
                            raise HubUnavailableError("Room changes repeated its event cursor")
                        seen.add(nxt)
                        cursor = nxt
                if cold:
                    shot, raw = self._cold(store, room, marks, witness, head)
                else:
                    shot, raw = self._incremental(store, room, marks, old, events, cursor)
            self._raw_marks = raw
        except Exception as error:
            if isinstance(error, HubReentrancyError):
                raise
            shot = HubSnapshot(reasons=(f"{type(error).__name__}: {error}",), as_of=self.clock())
            self._health = None
        self._publish(shot)
        return shot

    def _cards(self, store, old=None, dirty=(), *, full=False):
        if self.cards is None:
            from program_cards import ProgramCards
            self.cards = ProgramCards()
        if old is not None and not full:
            if not dirty:
                return old
            cores = sorted({_core(p) for p in dirty if isinstance(p, str) and re.fullmatch(r"[A-Z0-9]{6}", _core(p))})
            if not cores:
                return old
            result = {core: value for core, value in old.items() if core not in cores}
            result.update(self.cards.all(cores=cores, store=store))
            return result
        return self.cards.all(store=store)

    @staticmethod
    def _derived(programs, sessions):
        pauses = {_core(p): dict(row["pause"]) for p, row in programs.items()
                  if isinstance(row.get("pause"), Mapping) and row["pause"].get("in_force")}
        names = {_core(p): row.get("name") for p, row in programs.items() if row.get("name")}
        places = {sid: {k: row.get(source) for k, source in (
            ("program", "program"), ("conductor_n", "conductor_n"), ("parent", "parent"))}
            for sid, row in sessions.items()}
        return pauses, names, places

    @staticmethod
    def _project(raw):
        from hub_mark_projection import project_marks
        projected = project_marks(*raw)
        return {kind: MarkKindSnapshot(**value) for kind, value in projected.items()}

    def _cold(self, store, room, marks, witness, head):
        sessions = {row["id"]: row for row in self._drain(room, "sessions")}
        evidence_ans = _answer(room.session_evidence(sessions))
        evidence = evidence_ans["data"]
        programs = {row["program"]: row for row in self._drain(room, "programs", include_sealed=True)}
        migrated, prog_migrated = marks.is_migrated(), ProgRecords.is_migrated(store)
        cards_migrated = CardsStore.is_migrated(store) if (prog_migrated and hasattr(store, "read")) else False
        self._force_cards_reload = False
        raw = ({}, {}, {}, {}, {}, {})
        if migrated:
            raw = (
                {(r.subject, r.kind, r.value): asdict(r) for r in marks.list_marks(include_cleared=True)},
                {(r.subject_kind, r.subject_id): asdict(r) for r in marks.list_notes(include_captured=False)},
                {r.view_id: asdict(r) for r in marks.list_views()},
                {r.tag_id: asdict(r) for r in marks.list_tag_defs()},
                {r["key"]: r["value"] for r in store.read("SELECT key, value FROM mark_meta")},
                {},
            )
        pauses, names, places = self._derived(programs, sessions)
        shot = HubSnapshot(
            status="ready", reasons=(), cursor=head, witness=witness, as_of=self.clock(),
            sessions_by_id=sessions, programs_by_handle=programs,
            engine_rows_by_id=evidence["rows"], engine_writer=evidence["writer"],
            coverage=evidence_ans.get("coverage") or {},
            cards_by_program=self._cards(store, full=True) if (prog_migrated and cards_migrated) else {},
            marks=self._project(raw), marks_migrated=migrated, prog_migrated=prog_migrated,
            cards_migrated=cards_migrated,
            primary_holder=_answer(room.holder("primary", index_only=True), allow_missing=True).get("data"),
            seals_latest=ProgRecords.seals_latest(store) if prog_migrated else {},
            seal_queue=ProgRecords.seal_queue_status(store) if prog_migrated else {},
            pauses_by_program=pauses, program_names=names, placements=places)
        return shot, raw

    def _incremental(self, store, room, marks, old, events, cursor):
        """Patch changed rows and share unchanged frozen bodies with the prior publication."""
        sessions, programs = old.sessions_by_id, old.programs_by_handle
        engine_rows = old.engine_rows_by_id
        raw = tuple(dict(part) for part in self._raw_marks)
        dirty, changed, forgotten = set(), set(), set()
        cards_full = False
        # Existing standing-role binds do not all emit tenure.changed. Keep the
        # one primary holder lookup in this same lap/Store so numbering remains
        # reactive without a request-thread reader or an extra standing loop.
        holder = _answer(room.holder("primary", index_only=True), allow_missing=True).get("data")
        seals, queue = old.seals_latest, old.seal_queue
        for ev in events:
            kind, sid, program = ev["kind"], ev.get("session"), ev.get("program")
            if sid and kind in SESSION_EVENT_KINDS:
                changed.add(sid)
            if sid and kind == "session.forgotten":
                forgotten.add(sid)
            if program and (kind in PROGRAM_CARD_EVENT_KINDS or kind in CARD_DETAIL_EVENT_KINDS or kind == "leg.changed"):
                dirty.add(program)
            if kind == "prog.report_changed" or (kind in CARD_DETAIL_EVENT_KINDS and not program):
                cards_full = True
            if kind in MARK_EVENT_KINDS:
                self._patch_mark(marks, raw, ev)
        for handle, row in programs.items():
            pause = row.get("pause") or {}
            deadline = pause.get("until") if isinstance(pause, Mapping) else None
            if isinstance(deadline, (float, int)) and old.as_of < deadline <= self.clock():
                dirty.add(handle)
        evidence_ans = _answer(room.session_evidence(changed))
        evidence = evidence_ans["data"]
        coverage = evidence_ans.get("coverage") or {}
        affected = {backend for backend in ("claude", "opencode", "antigravity")
                    if old.coverage.get(backend) != coverage.get(backend)}
        coverage_ids = {sid for sid, row in sessions.items() if row.get("backend") in affected} - changed
        if coverage_ids:
            changed.update(coverage_ids)
            dirty.update(sessions[sid]["program"] for sid in coverage_ids if sessions[sid].get("program"))
            extra = _answer(room.session_evidence(coverage_ids))["data"]
            evidence = {**evidence, "rows": {**evidence["rows"], **extra["rows"]}}
        if changed:
            sessions, engine_rows = dict(sessions), dict(engine_rows)
            rows = room.sessions_by_id(sorted(changed))
            if not isinstance(rows, dict) or rows.get("ok") is False:
                raise HubUnavailableError("Room sessions_by_id could not answer")
            for sid in changed:
                if sid in rows and sid not in forgotten:
                    sessions[sid] = rows[sid]
                else:
                    sessions.pop(sid, None)
        for sid in changed:
            if sid in evidence["rows"] and sid not in forgotten:
                engine_rows[sid] = evidence["rows"][sid]
            else:
                engine_rows.pop(sid, None)
        if dirty:
            programs = dict(programs)
            rows = self._drain(room, "programs", handles=sorted(dirty), include_sealed=True)
            found = {r["program"]: r for r in rows}
            for handle in dirty:
                programs.pop(handle, None)
            programs.update(found)
            updated_seals = ProgRecords.seals_latest(store, handles=dirty)
            seals = {k: v for k, v in seals.items() if k not in {_core(p) for p in dirty}}
            seals.update(updated_seals)
        if any(ev["kind"].startswith("prog.seal") or ev["kind"] == "prog.reopened" for ev in events):
            seals = ProgRecords.seals_latest(store)
        if any(ev["kind"] == "prog.seal_request_changed" for ev in events):
            queue = ProgRecords.seal_queue_status(store)
        migrated = old.marks_migrated or marks.is_migrated()
        if migrated and not old.marks_migrated:
            return self._cold(store, room, marks, old.witness, cursor)
        prog_migrated = old.prog_migrated or ProgRecords.is_migrated(store)
        if prog_migrated and not old.prog_migrated:
            return self._cold(store, room, marks, old.witness, cursor)
        cards_migrated = old.cards_migrated or (
            CardsStore.is_migrated(store) if (prog_migrated and hasattr(store, "read")) else False
        )
        if cards_migrated and not old.cards_migrated:
            return self._cold(store, room, marks, old.witness, cursor)
        force_cards = self._force_cards_reload
        self._force_cards_reload = False
        if dirty or changed:
            pauses, names, places = self._derived(programs, sessions)
        else:
            pauses, names, places = old.pauses_by_program, old.program_names, old.placements
        shot = HubSnapshot(
            previous=old,
            status="ready", reasons=(), cursor=cursor, witness=old.witness, as_of=self.clock(),
            sessions_by_id=sessions, programs_by_handle=programs,
            engine_rows_by_id=engine_rows, engine_writer=evidence["writer"],
            coverage=coverage,
            cards_by_program=(
                self._cards(store, old.cards_by_program, dirty, full=force_cards or cards_full)
                if (prog_migrated and cards_migrated) else {}
            ),
            marks=self._project(raw) if any(ev["kind"] in MARK_EVENT_KINDS for ev in events) else old.marks,
            marks_migrated=migrated, prog_migrated=prog_migrated, cards_migrated=cards_migrated,
            primary_holder=holder, seals_latest=seals, seal_queue=queue,
            pauses_by_program=pauses, program_names=names, placements=places)
        return shot, raw

    @staticmethod
    def _patch_mark(marks, raw, ev):
        rows, notes, views, tags, meta, revisions = raw
        domain, entity = str(ev.get("subject") or "").split(":", 1)
        kind = ev["kind"]
        if kind == "mark.changed":
            if domain == "tag":
                for key in [k for k in rows if k[0] == entity and k[1] == "tag"]:
                    del rows[key]
                for row in marks.list_marks("tag", subject=entity):
                    rows[(row.subject, row.kind, row.value)] = asdict(row)
            else:
                row = marks.get_mark(entity, domain, include_cleared=True)
                # Non-tag values can change (read true/false, a renamed session).
                # Their unique identity is subject + kind, not the previous value.
                for key in [k for k in rows if k[0] == entity and k[1] == domain]:
                    del rows[key]
                key = (entity, domain, row.value if row else "")
                if row:
                    rows[key] = asdict(row)
                else:
                    rows.pop(key, None)
            from engine.mark.store import _mark_revision
            route, shard = _mark_revision(domain, entity)
            revisions[(route, shard)] = f"hub:{ev['id']}"
        elif kind == "mark.note_changed":
            row = marks.get_note(domain, entity, include_captured=False)
            if row:
                notes[(domain, entity)] = asdict(row)
            else:
                notes.pop((domain, entity), None)
            route = {"turn": "item-favorites", "session": "session-notes",
                     "view_saved": "view-saved", "view_recent": "view-roots"}.get(domain, domain)
            revisions[(route, None)] = f"hub:{ev['id']}"
        elif kind == "mark.view_changed":
            row = marks.get_view(entity)
            if row:
                views[entity] = asdict(row)
            else:
                views.pop(entity, None)
            for route in ("view-saved", "view-roots"):
                revisions[(route, None)] = f"hub:{ev['id']}"
        elif kind == "mark.tag_def_changed":
            row = marks.get_tag_def(entity)
            if row:
                tags[entity] = asdict(row)
            else:
                tags.pop(entity, None)
            revisions[("item-tags", None)] = f"hub:{ev['id']}"
        elif kind == "mark.meta_changed":
            meta[entity] = marks.get_meta(entity)
            route = {"view_roots_limit": "view-roots", "round_reads_since": "round-reads"}.get(entity)
            if route:
                revisions[(route, None)] = f"hub:{ev['id']}"

    def refresh_domain_sync(self, min_event_id, timeout=2.0):
        if min_event_id is None:
            return self.snapshot()
        if getattr(self._in_hub_io, "active", False):
            raise HubReentrancyError("refresh_domain_sync must run after the writer and outside Hub I/O")
        deadline = time.monotonic() + timeout
        with self._condition:
            publication = self._publication
            self.start()
            self._wake.set()
            while True:
                shot = self.snapshot()
                if shot.status == "ready" and shot.cursor >= min_event_id:
                    try:
                        stat = self.path.stat()
                        same_file = shot.witness is None or shot.witness[:2] == (stat.st_ino, stat.st_dev)
                    except OSError:
                        same_file = False
                    if same_file:
                        return shot
                if shot.status == "unavailable" and self._publication > publication:
                    raise HubUnavailableError("; ".join(shot.reasons), committed_event_id=min_event_id)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise HubRefreshTimeout("the committed event is not visible in the Hub yet",
                                            committed_event_id=min_event_id)
                self._condition.wait(remaining)

    def marks_document(self, kind):
        shot = self.require_ready()
        if not shot.marks_migrated:
            from engine.mark.addresses import MarkMigrationPendingError
            raise MarkMigrationPendingError("mark migration pending; run oc.sh room mark import-legacy")
        item = shot.marks[kind]
        return {"schemaVersion": 1, "kind": kind, "revision": item.revision,
                "entries": thaw(item.entries), **thaw(item.data)}

    def refresh_cards_sync(self, timeout=2.0):
        """Force one Hub lap so the latest typed SQLite cards are published before the cards builder reads them."""
        deadline = time.monotonic() + timeout
        with self._condition:
            publication = self._publication
            self._force_cards_reload = True
            self.start()
            self._wake.set()
            while True:
                shot = self.snapshot()
                if self._publication > publication:
                    if shot.status != "ready":
                        raise HubUnavailableError("; ".join(shot.reasons))
                    return shot
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise HubRefreshTimeout("the typed cards refresh is not visible in the Hub yet")
                self._condition.wait(remaining)

    def conductor_hold_refusal(self, program, session):
        """Keep the existing Conductor hold fence on the serialized Room boundary."""
        from conductor_fence import _unverifiable, program_handle
        handle = program_handle(program)
        with self._io() as store:
            ans = _answer(Room(store).holds(f"program:{handle}", session=session,
                                            role="conductor", index_only=True))
        data = ans.get("data") or {}
        if data.get("ok") is True:
            return None
        return data.get("refusal") or _unverifiable(handle, "the holder authority is unreadable")

    def mark_item_body(self, subject_kind, item_id):
        with self._io() as store:
            row = MarkStore(store).get_note(subject_kind, item_id, include_deleted=True)
        if row is None or row.captured is None:
            return None
        from item_stars import CaptureError
        if hashlib.sha256(row.captured.encode()).hexdigest() != row.captured_sha256:
            raise CaptureError(502, "read-failure", "the captured item failed its SHA-256 check")
        return json.loads(row.captured)

    def view_note_versions(self, view_id, subject_kind="view_saved"):
        with self._io() as store:
            return MarkStore(store).note_versions(subject_kind, view_id)

    def retained_program_stars(self, cores):
        from engine.mark.addresses import to_wire
        wanted = {_core(c) for c in cores}
        with self._io() as store:
            marks, result = MarkStore(store), {}
            for core in wanted:
                row = marks.get_mark(f"program:[ap:{core}]", "star", include_cleared=True)
                if row and row.cleared_at is not None:
                    result[to_wire(row.subject)] = {"pinned_at": row.set_at,
                        **({"mark": "keep"} if row.meta.get("retained_keep") is True else {})}
        return result

    def session_lookup(self, sid):
        shot = self.require_ready()
        if sid in shot.sessions_by_id:
            return thaw(shot.sessions_by_id[sid])
        with self._io() as store:
            ans = _answer(Room(store).session(sid, index_only=True), allow_missing=True)
            return ans.get("data")

    def session_glance(self, sid):
        with self._io() as store:
            return _answer(Room(store).turns(sid, last=40, limit=40, body=True, include_tool_bodies=False),
                           listing=True, allow_missing=True)

    def view_root_context(self, root_handle, *, max_sessions=500, max_tenures=500):
        shot = self.require_ready()
        sessions = {sid: thaw(row) for sid, row in shot.sessions_by_id.items()
                    if row.get("socket") == root_handle or row.get("program") == root_handle}
        tenures = []
        if root_handle in shot.programs_by_handle:
            with self._io() as store:
                tenures = self._drain(Room(store), "tenures", scope=root_handle, index_only=True,
                                      maximum=min(max_tenures, 500))
        return {"sessions": list(sessions.values())[:min(max_sessions, 500)], "tenures": tenures,
                "program": thaw(shot.programs_by_handle.get(root_handle))}

    def view_turns(self, sid, *, maximum=500):
        """The bounded View writer's stored tool evidence, never a native cold fallback."""
        with self._io() as store:
            return self._turns(Room(store), sid, 200, min(maximum, 500), body=True, include_tool_bodies=True)

    @staticmethod
    def _turns(room, sid, page_size, maximum, **kwargs):
        pages, cursor, seen = [], None, set()
        count = 0
        while count < maximum:
            size = min(page_size, maximum - count)
            ans = _answer(room.turns(sid, last=size, limit=size, cursor=cursor, **kwargs), listing=True)
            pages.append(ans["items"])
            count += len(ans["items"])
            if not ans.get("has_more"):
                break
            nxt = ans.get("next_cursor")
            if not nxt or nxt == cursor or nxt in seen:
                raise HubUnavailableError("Room turns repeated or omitted a continuation cursor")
            seen.add(nxt)
            cursor = nxt
        return [item for page in reversed(pages) for item in page], ans

    def claude_turn_facts(self, uid, *, fork_at=None, page_size=100, max_turns=2000):
        row = self.require_ready().sessions_by_id.get(f"cc-{uid}")
        fork_at = fork_at if fork_at is not None else (row or {}).get("fork_at")
        with self._io() as store:
            room = Room(store)
            if fork_at is None:
                ans = _answer(room.session(f"cc-{uid}", index_only=True), allow_missing=True)
                fork_at = (ans.get("data") or {}).get("fork_at")
            items, ans = self._turns(room, f"cc-{uid}", page_size, min(max_turns, 2000), body=False)
        from claude_reader import turn_facts_from_room_turns
        return turn_facts_from_room_turns(items, complete=not ans.get("has_more"), fork_at=fork_at)

    def primary_holder(self):
        return self.require_ready().primary_holder

    def program_cards_all(self):
        return thaw(self.require_ready().cards_by_program)

    def program_card(self, core):
        return thaw(self.require_ready().cards_by_program.get(_core(core)))

    def watched_evidence(self, sid):
        shot = self.require_ready()
        return thaw(shot.engine_rows_by_id.get(sid) or shot.sessions_by_id.get(sid) or {})

    def places(self, ids):
        places = self.require_ready().placements
        return {sid: thaw(places[sid]) for sid in ids if sid in places}

    def program_shape(self, core, *, limit=1024 * 1024):
        from program_shape import TooLarge
        with self._io() as store:
            shape = Meta(store).program(f"[ap:{_core(core)}]", shape=True).shape
        if len(json.dumps(shape, ensure_ascii=False).encode()) > limit:
            raise TooLarge(f"the program's shape is larger than {limit} bytes; not cropped")
        return shape

    def health_snapshot(self, max_age=5.0):
        cached = self._health
        if cached is not None and self.clock() - cached["at"] < max_age:
            return cached
        with self._io() as store, store.read_snapshot():
            # A concurrent demand may have completed while this caller waited.
            cached = self._health
            if cached is not None and self.clock() - cached["at"] < max_age:
                return cached
            from engine.seats.watch import reaping
            room = Room(store)
            health = _answer(room.health())
            standing = {role: _answer(room.holder(f"role:{role}", index_only=True), allow_missing=True).get("data")
                        for role in room.seats.roles.roles}
            reading = freeze({"health": health, "standing": standing,
                              "reaping_queue": reaping(store, at=self.clock()), "at": self.clock()})
        self._health = reading
        return reading

    def boom_migrated(self):
        with self._io() as store:
            return Boom.is_migrated(store)

    def boom_program(self, handle):
        """Read program and answer metadata in one snapshot, then verify body and cut outside the Hub I/O lock."""
        meta = None
        with self._io() as store, store.read_snapshot():
            room = Room(store)
            res = _answer(room.boom(handle, include_runs=True), allow_missing=True)
            page = _answer(room.program(handle, index_only=True), allow_missing=True)
            account = (res.get("data") or {}).get("account") or {}
            if account.get("published_run_id"):
                meta = Boom.read_account_meta(store, handle, account["published_run_id"])
        # Room's metadata read and connection are finished before large body I/O.
        if meta is not None:
            res["data"]["body"] = Boom.verify_and_load_answer(meta)["text"]
        return res, page

    def boom_questions(self, handle):
        with self._io() as store:
            res = _answer(Room(store).boom(handle), allow_missing=True)
        if res.get("ok"):
            from engine.room import _read_permanent_questions
            res["data"]["questions"] = _read_permanent_questions(res["data"]["program_uuid"])
        return res

    def boom_run(self, run_or_op_id):
        with self._io() as store:
            return _answer(Room(store).boom_run(run_or_op_id), allow_missing=True)

    def boom_answer_meta(self, handle, key):
        with self._io() as store, store.read_snapshot():
            return Boom.read_account_meta(store, handle, key)


_default_hub = None
_default_lock = threading.Lock()


def get_hub():
    """Resolve the process Hub lazily; importing App modules opens no database."""
    global _default_hub
    with _default_lock:
        if _default_hub is None:
            _default_hub = AppRoomHub()
        return _default_hub


def set_hub(hub):
    """Bind the process Hub at server startup, or an isolated test's Hub."""
    global _default_hub
    with _default_lock:
        _default_hub = hub
