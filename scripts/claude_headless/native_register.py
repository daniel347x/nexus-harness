"""The host's register of native items the inventory does not know (P5 §5, V2a).

One record per ``‹runtime›/‹surface›/‹name›``, served from memory as ``health.native_surface`` and never as a
refusal: an unknown native item changes nothing about a healthy session. The durable object lives in the store's
``meta`` table under :data:`META_KEY` and holds only what a restart must keep — each record's first sight and
what it was, plus the overflow count. Counts and ``last_at`` are this process's memory; a restart starts them
again.

**The one durability rule.** An event that carries a name must never commit without that name's record. So a
sight of a key that is not yet confirmed writes the whole object *inside the site's open transaction*: the one
that commits the event. A store error there is never caught — the transaction fails as a whole and the event
does not commit without its record. With no transaction open the write is its own transaction, and its clean
return confirms the records it carried. A confirmed key costs a lookup and writes nothing.

The name rule runs first, in memory, and cannot fail: a lone surrogate is written as its escape (``Store.meta_set``
encodes with ``ensure_ascii=False``, so a raw one would be refused at the bind), any non-string value is named by
its JSON text, and a name over 200 characters is cut and ends in ``…``.
"""
from __future__ import annotations

import json
import sqlite3
import time

import native_surface

META_KEY = "native_surface.unknown"
"""The one durable key: ``{"records": {…}, "overflow": {"count": int}}`` (P5 §5.1)."""

CAP = 256
"""At most this many records; a new key evicts the one seen longest ago and counts the loss."""

EFFECTS = frozenset({"recorded", "dropped", "refuses_collection", "holds_settlement", "refused", "observation_blocked"})
"""The six words a site may record: what an unknown did, never what it will do."""

_STORAGE_ERRORS = (OSError, sqlite3.Error, MemoryError)
_NAME_LIMIT = 200


def _normalize(name) -> str:
    """The storable name of any value read from a native stream. Pure, in memory, never raises."""
    if isinstance(name, str):
        if any(0xD800 <= ord(character) <= 0xDFFF for character in name):
            name = "".join(f"\\u{ord(character):04x}" if 0xD800 <= ord(character) <= 0xDFFF else character
                           for character in name)
    else:
        name = json.dumps(name, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    if len(name) > _NAME_LIMIT:
        name = name[:_NAME_LIMIT - 1] + "…"
    return name


class Register:
    """One record per unknown native item, bounded, and written with the event that carried it."""

    def __init__(self, store, *, known=native_surface.known, cap=CAP):
        self.store, self.known, self.cap = store, known, cap
        self._records: dict[str, dict] = {}
        self._overflow_count = 0
        self._load()

    # ------------------------------------------------------------------ load, prune and persist

    def _load(self) -> None:
        """Read the durable object; drop every record the loaded inventory knows; persist what changed."""
        stored = self.store.meta_get(META_KEY, None)
        changed = not isinstance(stored, dict)
        records = stored.get("records") if isinstance(stored, dict) else None
        overflow = stored.get("overflow") if isinstance(stored, dict) else None
        if not isinstance(records, dict):
            records = {}
            changed = True
        kept: dict[str, dict] = {}
        for key, record in records.items():
            if not (isinstance(key, str) and isinstance(record, dict)):
                changed = True
                continue
            parts = key.split("/", 2)
            if len(parts) != 3:
                changed = True
                continue
            runtime, surface, name = parts
            if self.known(runtime, surface, name):
                changed = True  # a reviewed item leaves the store at the next start (P5 §5.1)
                continue
            first_at = record.get("first_at")
            versions = [version for version in record.get("versions") or () if isinstance(version, str)]
            effect = record.get("effect") if record.get("effect") in EFFECTS else "recorded"
            first_session = record.get("first_session") if isinstance(record.get("first_session"), str) else None
            kept[key] = {"key": key, "runtime": runtime, "surface": surface, "name": name,
                         "first_at": first_at if isinstance(first_at, (int, float)) else 0.0,
                         "first_session": first_session, "versions": versions, "effect": effect,
                         "count": 0, "last_at": first_at if isinstance(first_at, (int, float)) else 0.0,
                         "confirmed": True}
        count = (overflow or {}).get("count") if isinstance(overflow, dict) else None
        self._overflow_count = count if isinstance(count, int) and count > 0 else 0
        if not isinstance(overflow, dict) or not isinstance(overflow.get("count"), int):
            changed = True
        if changed and len(kept) < self.cap:
            self._overflow_count = 0  # overflow closes on restart once the register is below its cap
        self._records = kept
        if changed and stored is not None:
            try:
                self.store.meta_set(META_KEY, self._durable_payload(), defer_sync=True)
            except _STORAGE_ERRORS:
                pass  # the start goes on: the next observation or tick writes the cleaned object

    def _durable_payload(self) -> dict:
        """Exactly what a restart must keep: first sight and identity, and the overflow count (no counts, no last_at)."""
        return {"records": {key: {"first_at": record["first_at"],
                                  "first_session": record["first_session"],
                                  "versions": list(record["versions"]),
                                  "effect": record["effect"]}
                            for key, record in self._records.items()},
                "overflow": {"count": self._overflow_count}}

    def _persist(self) -> None:
        """Write the whole object in the caller's transaction; a store error is the caller's to handle."""
        self.store.meta_set(META_KEY, self._durable_payload(), defer_sync=True)

    def _confirm_all(self) -> None:
        for record in self._records.values():
            record["confirmed"] = True

    # ------------------------------------------------------------------ observation

    # @beacon[
    #   id=native-register@Register.observe,
    #   slice_labels=opc-runtime-compat,opc-claude-host-sessions,opc-neon-host,
    #   kind=ast,
    #   comment=Record an unknown native item once per runtime/surface/name: until flush confirms a record at the next tick it is written to meta in every transaction that commits an event carrying its name; a store error on that write inside an open transaction is never caught, so the event and its record commit together or not at all; counts in memory; at most 256 records, the one seen longest ago dropped first and counted; served as health.native_surface,
    # ]
    def observe(self, runtime, surface, name, *, effect, session=None, version=None) -> None:
        """Record one unknown native item. Never refuses anything; a store failure follows the site's transaction."""
        if effect not in EFFECTS:
            raise ValueError(f"unknown native-surface effect {effect!r}")
        normalized = _normalize(name)
        key = f"{runtime}/{surface}/{normalized}"
        now = time.time()
        record = self._records.get(key)
        if record is None:
            if len(self._records) >= self.cap:
                oldest = min(self._records.values(),
                             key=lambda row: (row["last_at"], row["first_at"], row["key"]))
                del self._records[oldest["key"]]
                self._overflow_count += 1
            record = {"key": key, "runtime": runtime, "surface": surface, "name": normalized,
                      "first_at": now, "first_session": session if isinstance(session, str) else None,
                      "versions": [], "effect": effect, "count": 0, "last_at": now, "confirmed": False}
            self._records[key] = record
        record["count"] += 1
        record["last_at"] = now
        if isinstance(version, str) and version and version not in record["versions"]:
            record["versions"].append(version)
        if record["confirmed"]:
            return  # a known-to-be-durable key costs a lookup and writes nothing
        in_transaction = bool(getattr(self.store, "depth", 0))
        if in_transaction:
            # Never caught: the enclosing Store.batch rolls the event and this record back together.
            self._persist()
            return
        try:
            self._persist()
        except _STORAGE_ERRORS:
            return  # unconfirmed in memory; flush retries at the next tick
        self._confirm_all()

    def flush(self) -> None:
        """Write every record a site's rolled-back transaction never confirmed. Called from the lifecycle tick."""
        if not any(not record["confirmed"] for record in self._records.values()):
            return
        try:
            self._persist()
        except _STORAGE_ERRORS:
            return  # still unconfirmed; the next tick tries again
        self._confirm_all()

    # ------------------------------------------------------------------ the served answer

    def health(self) -> dict:
        """`health.native_surface`, from memory with no store read (P5 §5.3)."""
        return {"inventory": native_surface.revision(),
                "unknown": [{"key": record["key"], "runtime": record["runtime"],
                             "surface": record["surface"], "name": record["name"],
                             "effect": record["effect"], "first_at": record["first_at"],
                             "last_at": record["last_at"], "count": record["count"],
                             "first_session": record["first_session"],
                             "versions": list(record["versions"])}
                            for record in sorted(self._records.values(), key=lambda row: row["key"])],
                "overflow": {"count": self._overflow_count}}
