"""Dan's engine star and Keep facade over Room.marks and MarkStore (U7-P13).

Every read (`get`, `all`) goes strictly through paginated `Room.marks(kind="star"|"keep")`
(I-4, fail-closed; zero direct reader handles or pre-migration probes). Every write
(`set`, `mark`, `apply_batch`, `remove_many`, `restore`) attests its actor via aligned I-3
(`session_identity` + `check_caller`, or an attested `app:*` unit via `attested_unit`) and
commits inside `MarkStore.batch()`.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import contextmanager
import re
import threading
import time
from typing import Any

from engine.identity import IdentityRefused, attested_unit, session_identity
from engine.mark import MarkNotFoundError, MarkStore, addresses
from engine.room import Room
from engine.state.sessions import check_caller
from engine.store import Store


# Syntax-only wire-key pattern (Desk D-351: validates canonical key spelling only, never derives engine).
_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_PIN_KEY = re.compile(
    r"(?:program:[A-Z0-9]{6}|program:\[ap:[A-Z0-9]{6}\]"
    r"|session:(?:(?:opencode:)?ses_[A-Za-z0-9]+"
    r"|(?:claude:)?cc-" + _UUID + r"(?:/agent-[A-Za-z0-9_-]+)?"
    r"|(?:antigravity:)?agy-" + _UUID + r"))"
)


class PinsReadError(RuntimeError):
    """Room could not be read or returned an error for a mark/session lookup."""


class _SnapshotCursor:
    """Minimal read-only cursor adapting ReadSnapshot.read for check_caller."""

    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def fetchone(self) -> Any:
        return self._rows[0] if self._rows else None


class _SnapshotTx:
    """Minimal read-only Tx adapter over Store.read_snapshot() for check_caller."""

    def __init__(self, snap: Any) -> None:
        self._snap = snap

    def execute(self, sql: str, args: Sequence[Any] = ()) -> _SnapshotCursor:
        return _SnapshotCursor(list(self._snap.read(sql, args)))


# @beacon[
#   id=opc-history@SessionPins,
#   slice_labels=opc-history,opc-pane,opc-data-map,
#   kind=ast,
#   comment=Program and session star/Keep facade: reads strictly through paginated Room.marks(kind='star'|'keep', subject_prefix=...) selecting only the program/session namespaces and resolving session engines via Room.session (zero prefix derivation, zero direct store readers, zero retained/snapshot/standing); writes attest I-3 actor (session_identity + check_caller or attested app:* unit) before committing inside MarkStore.batch().,
# ]
class SessionPins:
    """Active star and Keep facade over Room.marks (reads) and MarkStore (I-3 attested writes)."""

    _store_name = "stars"
    _payload = "pins"

    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.time,
        store: Store | None = None,
        room: Any = None,
    ) -> None:
        self.clock = clock
        self.lock = threading.Lock()
        self._store = store
        self._room_obj = room

    @staticmethod
    def _check_key(key: Any) -> None:
        if not isinstance(key, str) or not _PIN_KEY.fullmatch(key):
            raise ValueError("a session:<session key> or program:<CORE> pin key is required")

    @staticmethod
    def _subject(key: str) -> str:
        """Canonical mark subject for an accepted program spelling or session wire key."""
        if key.startswith("program:[ap:"):
            return addresses.to_canonical("program:" + key[len("program:[ap:"):-1])
        return addresses.to_canonical(key)

    @contextmanager
    def _room(self):
        """Yield a read-only Room handle (injected room, Room.over(store), or Room.open())."""
        if self._room_obj is not None:
            yield self._room_obj
            return
        if self._store is not None:
            yield Room.over(self._store, clock=self.clock)
            return
        room = Room.open()
        try:
            yield room
        finally:
            room.store.close()

    @contextmanager
    def _write_store(self):
        """Yield a writable Store handle (injected store or Store.open())."""
        if self._store is not None:
            yield self._store
            return
        store = Store.open()
        try:
            yield store
        finally:
            store.close()

    @staticmethod
    def _attest_actor(
        store: Store,
        *,
        environ: Mapping[str, Any] | None = None,
        attested_actor: bool = False,
        cgroup_file: Any = None,
        ns_link: Any = None,
        config_path: Any = None,
    ) -> str:
        """Attest the caller via aligned I-3: either an app:* system unit or session_identity + check_caller."""
        if attested_actor:
            kind, unit = attested_unit(
                cgroup_file=cgroup_file,
                ns_link=ns_link,
                environ=environ,
                config_path=config_path,
            )
            if kind != "app":
                raise IdentityRefused(
                    "not_attested",
                    f"SessionPins write requires an app:* unit or attested session, got {kind}:{unit}",
                )
            return f"{kind}:{unit}"
        sid = session_identity(environ)
        with store.read_snapshot() as snap:
            check_caller(_SnapshotTx(snap), sid, env=environ)
        return sid

    @staticmethod
    def _paginate_marks(
        room: Any,
        *,
        kind: str,
        subject: str | None = None,
        subject_prefix: str | None = None,
    ) -> list[dict[str, Any]]:
        """Read every active mark row of kind (and optional exact subject or prefix) through paginated Room.marks."""
        items: list[dict[str, Any]] = []
        cursor: str | None = None
        seen_cursors: set[str] = set()
        while True:
            kwargs: dict[str, Any] = {"kind": kind, "limit": 100}
            if subject is not None:
                kwargs["subject"] = subject
            if subject_prefix is not None:
                kwargs["subject_prefix"] = subject_prefix
            if cursor is not None:
                kwargs["cursor"] = cursor
            ans = room.marks(**kwargs)
            if not isinstance(ans, dict) or ans.get("ok") is not True:
                code = ans.get("code") if isinstance(ans, dict) else "unreadable"
                err = ans.get("error") if isinstance(ans, dict) else repr(ans)
                raise PinsReadError(f"Room.marks({kind!r}) failed ({code}): {err}")
            batch = ans.get("items")
            if not isinstance(batch, list):
                raise PinsReadError(f"Room.marks({kind!r}) returned malformed items: {type(batch).__name__}")
            items.extend(batch)
            if not ans.get("has_more"):
                break
            nxt = ans.get("next_cursor")
            if not isinstance(nxt, str) or not nxt or nxt in seen_cursors:
                raise PinsReadError(f"Room.marks({kind!r}) pagination cursor did not advance")
            seen_cursors.add(nxt)
            cursor = nxt
        return items

    @staticmethod
    def _wire_key(room: Any, subject: str) -> str:
        """Convert one canonical subject to a wire key; session engine comes strictly from Room.session."""
        if subject.startswith("session:"):
            sid = subject[len("session:"):]
            ans = room.session(sid, live=False)
            if not isinstance(ans, dict):
                raise PinsReadError(f"Room.session({sid!r}) returned malformed reply")
            if ans.get("ok") is True:
                data = ans.get("data") or {}
                engine = data.get("engine") if isinstance(data, dict) else None
                if isinstance(engine, str) and engine in addresses.ENGINES:
                    return addresses.to_wire(subject, engine=engine)
                return addresses.to_wire(subject)
            if ans.get("code") == "not_found":
                return addresses.to_wire(subject)
            raise PinsReadError(f"Room.session({sid!r}) failed ({ans.get('code')}): {ans.get('error')}")
        return addresses.to_wire(subject)

    @classmethod
    def _room_entry(cls, room: Any, subject: str) -> dict[str, Any] | None:
        """One active wire entry read strictly through Room.marks."""
        stars = cls._paginate_marks(room, kind="star", subject=subject)
        if not stars:
            return None
        entry: dict[str, Any] = {"pinned_at": float(stars[0]["set_at"])}
        keeps = cls._paginate_marks(room, kind="keep", subject=subject)
        if keeps:
            entry["mark"] = "keep"
        return entry

    @classmethod
    def _room_entries(cls, room: Any) -> dict[str, dict[str, Any]]:
        """Every active program and session star entry read strictly through Room.marks prefix selectors."""
        kept = {
            row["subject"]
            for prefix in ("program:", "session:")
            for row in cls._paginate_marks(room, kind="keep", subject_prefix=prefix)
            if isinstance(row, dict) and isinstance(row.get("subject"), str)
        }
        entries: dict[str, dict[str, Any]] = {}
        for prefix in ("program:", "session:"):
            for row in cls._paginate_marks(room, kind="star", subject_prefix=prefix):
                if not isinstance(row, dict):
                    continue
                subject = row.get("subject")
                if not isinstance(subject, str) or not subject.startswith(("program:", "session:")):
                    continue
                entry: dict[str, Any] = {"pinned_at": float(row["set_at"])}
                if subject in kept:
                    entry["mark"] = "keep"
                entries[cls._wire_key(room, subject)] = entry
        return entries

    @staticmethod
    def _room_stars_revision(room: Any) -> str | None:
        """Read the recorded stars revision from Room.mark_revisions; None when no revision is recorded."""
        ans = room.mark_revisions(["stars"])
        if not isinstance(ans, dict):
            raise PinsReadError("Room.mark_revisions returned malformed reply")
        if ans.get("ok") is True:
            revs = (ans.get("data") or {}).get("revisions") or {}
            val = revs.get("stars")
            return str(val) if val is not None else None
        if ans.get("code") == "not_found":
            return None
        raise PinsReadError(f"Room.mark_revisions failed ({ans.get('code')}): {ans.get('error')}")

    def _apply_set(self, ms: MarkStore, key: str, pinned: bool) -> None:
        """Star or clear one key inside an open MarkStore write transaction."""
        subject = self._subject(key)
        if pinned:
            existing = ms.get_mark(subject, "star", include_cleared=True)
            preserve = (
                existing is None
                or existing.cleared_at is None
                or existing.meta.get("retained_keep") is not None
                or subject.startswith("program:")
            )
            ms.set_mark(subject, "star", preserve_set_at=preserve)
            return
        ms.clear_mark(subject, "star", retain=subject.startswith("program:"))

    def _apply_mark(self, ms: MarkStore, key: str, value: str | None) -> bool:
        """Set or remove one Keep inside an open MarkStore write transaction; missing pin answers False."""
        subject = self._subject(key)
        if value == "keep":
            try:
                ms.set_mark(subject, "keep")
            except MarkNotFoundError:
                return False
            return True
        if ms.get_mark(subject, "star") is None:
            return False
        ms.clear_mark(subject, "keep")
        return True

    def get(self, key: str) -> dict[str, Any] | None:
        """One active pin entry via Room.marks, with mark 'keep' when kept; None when not active."""
        self._check_key(key)
        with self.lock, self._room() as room:
            return self._room_entry(room, self._subject(key))

    def all(self) -> dict[str, dict[str, Any]]:
        """Every active program and session star entry via paginated Room.marks."""
        with self.lock, self._room() as room:
            return self._room_entries(room)

    def _set_change(self, key: str, pinned: bool):
        def change(ms: MarkStore) -> None:
            self._apply_set(ms, key, pinned)

        return change

    def set(
        self,
        key: str,
        pinned: bool = True,
        *,
        environ: Mapping[str, Any] | None = None,
        attested_actor: bool = False,
        cgroup_file: Any = None,
        ns_link: Any = None,
        config_path: Any = None,
    ) -> bool:
        """Star or unstar one key after I-3 actor attestation."""
        self._check_key(key)
        with self.lock, self._write_store() as store:
            self._attest_actor(
                store,
                environ=environ,
                attested_actor=attested_actor,
                cgroup_file=cgroup_file,
                ns_link=ns_link,
                config_path=config_path,
            )
            ms = MarkStore(store, clock=self.clock)
            ms.batch(self._set_change(key, pinned))
        return bool(pinned)

    def _mark_change(self, key: str, value: str | None):
        def change(ms: MarkStore) -> bool:
            return self._apply_mark(ms, key, value)

        return change

    def mark(
        self,
        key: str,
        value: str | None,
        *,
        environ: Mapping[str, Any] | None = None,
        attested_actor: bool = False,
        cgroup_file: Any = None,
        ns_link: Any = None,
        config_path: Any = None,
    ) -> bool:
        """Set ('keep') or remove (None) one existing pin's Keep mark after I-3 actor attestation."""
        self._check_key(key)
        if value not in ("keep", None):
            raise ValueError("a pin mark is 'keep' or None")
        with self.lock, self._write_store() as store:
            self._attest_actor(
                store,
                environ=environ,
                attested_actor=attested_actor,
                cgroup_file=cgroup_file,
                ns_link=ns_link,
                config_path=config_path,
            )
            ms = MarkStore(store, clock=self.clock)
            return bool(ms.batch(self._mark_change(key, value)))

    @staticmethod
    def _tx_entry(ms: MarkStore, subject: str) -> dict[str, Any] | None:
        """In-transaction entry snapshot strictly inside MarkStore.batch() for prior/result deltas."""
        row = ms.get_mark(subject, "star")
        if row is None:
            return None
        entry: dict[str, Any] = {"pinned_at": float(row.set_at)}
        if ms.get_mark(subject, "keep") is not None:
            entry["mark"] = "keep"
        return entry

    # @beacon[
    #   id=opc-history@SessionPins.apply_batch,
    #   slice_labels=opc-history,opc-marks,
    #   kind=ast,
    #   comment=Attests I-3 actor (session_identity + check_caller or attested app:* unit), executes multi-key star/Keep callbacks inside ONE outer MarkStore.batch() write transaction, and reads back active entries and recorded stars revision strictly via Room.marks and Room.mark_revisions.,
    # ]
    def apply_batch(
        self,
        changes: Iterable[tuple[str, Callable[[MarkStore], Any]]],
        *,
        environ: Mapping[str, Any] | None = None,
        attested_actor: bool = False,
        cgroup_file: Any = None,
        ns_link: Any = None,
        config_path: Any = None,
    ) -> dict[str, Any]:
        """Run per-key mark mutations in one transaction after I-3 attestation; read back via Room."""
        change_list = list(changes)
        for key, _ in change_list:
            self._check_key(key)
        with self.lock, self._write_store() as store:
            actor = self._attest_actor(
                store,
                environ=environ,
                attested_actor=attested_actor,
                cgroup_file=cgroup_file,
                ns_link=ns_link,
                config_path=config_path,
            )
            ms = MarkStore(store, clock=self.clock)

            def batch(tx_ms: MarkStore) -> list[tuple[str, dict[str, Any] | None, dict[str, Any] | None]]:
                outcomes: list[tuple[str, dict[str, Any] | None, dict[str, Any] | None]] = []
                for key, change in change_list:
                    subject = self._subject(key)
                    prior = self._tx_entry(tx_ms, subject)
                    change(tx_ms)
                    outcomes.append((key, prior, self._tx_entry(tx_ms, subject)))
                return outcomes

            outcomes = ms.batch(batch)
            room = self._room_obj if self._room_obj is not None else Room.over(store, clock=self.clock)
            return {
                "published": True,
                "actor": actor,
                "outcomes": outcomes,
                "entries": self._room_entries(room),
                "revision": self._room_stars_revision(room),
            }

    def remove_many(
        self,
        keys: Iterable[str],
        *,
        environ: Mapping[str, Any] | None = None,
        attested_actor: bool = False,
        cgroup_file: Any = None,
        ns_link: Any = None,
        config_path: Any = None,
    ) -> dict[str, dict[str, Any]]:
        """Clear stars in one transaction after I-3 attestation; return removed entries."""
        key_list = list(keys)
        for key in key_list:
            self._check_key(key)
        removed: dict[str, dict[str, Any]] = {}
        with self.lock, self._write_store() as store:
            self._attest_actor(
                store,
                environ=environ,
                attested_actor=attested_actor,
                cgroup_file=cgroup_file,
                ns_link=ns_link,
                config_path=config_path,
            )
            ms = MarkStore(store, clock=self.clock)

            def batch(tx_ms: MarkStore) -> None:
                for key in key_list:
                    subject = self._subject(key)
                    entry = self._tx_entry(tx_ms, subject)
                    if entry is None:
                        continue
                    tx_ms.clear_mark(subject, "star", retain=subject.startswith("program:"))
                    removed[key] = entry

            ms.batch(batch)
        return removed

    # @beacon[
    #   id=opc-history@SessionPins.restore,
    #   slice_labels=opc-history,opc-marks,
    #   kind=ast,
    #   comment=Multi-program and session Undo after I-3 actor attestation inside ONE outer MarkStore.batch() write transaction: skips keys already carrying an active star, restores set_at via set_mark(star, preserve_set_at=False), and re-applies Keep when entry.mark=='keep'.,
    # ]
    def restore(
        self,
        entries: Mapping[str, Mapping[str, Any]],
        *,
        environ: Mapping[str, Any] | None = None,
        attested_actor: bool = False,
        cgroup_file: Any = None,
        ns_link: Any = None,
        config_path: Any = None,
    ) -> dict[str, dict[str, Any]]:
        """Undo cleared pins in one transaction after I-3 attestation; active pins stay untouched."""
        if not isinstance(entries, Mapping):
            raise ValueError("restore needs a {pin key: {pinned_at, ...}} mapping")
        prepared: dict[str, dict[str, Any]] = {}
        for key, entry in entries.items():
            self._check_key(key)
            if not isinstance(entry, Mapping) or type(entry.get("pinned_at")) not in (int, float):
                raise ValueError("a restored pin needs a {pinned_at: epoch seconds} entry")
            prepared[key] = dict(entry)
        restored: dict[str, dict[str, Any]] = {}
        with self.lock, self._write_store() as store:
            self._attest_actor(
                store,
                environ=environ,
                attested_actor=attested_actor,
                cgroup_file=cgroup_file,
                ns_link=ns_link,
                config_path=config_path,
            )
            ms = MarkStore(store, clock=self.clock)

            def batch(tx_ms: MarkStore) -> None:
                for key, entry in prepared.items():
                    subject = self._subject(key)
                    if tx_ms.get_mark(subject, "star") is not None:
                        continue
                    tx_ms.set_mark(subject, "star", set_at=entry["pinned_at"], preserve_set_at=False)
                    if entry.get("mark") == "keep":
                        tx_ms.set_mark(subject, "keep")
                    restored[key] = dict(entry)

            ms.batch(batch)
        return restored
