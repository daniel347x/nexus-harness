"""The one-time W4-B cutover importer: legacy program stores → ``prog_records`` in one atomic transaction.

What a caller learns:

- ``plan_migration(store, settings, *, now=None)``: strictly read-only. Every ``program-cards/[A-Z0-9]{6}.json``,
  every ``program-seals.jsonl`` line and ``seal-queue.json`` is validated whole — a corrupt card, a bad ledger line or
  a damaged queue raises ``ProgInvalidRecord`` immediately, never a silent skip — and the exact rows to insert, the
  ordered seal transition histories and the stripped card caches come back as one plan.
- ``apply_migration(store, settings, *, plan=None, now=None)``: already-migrated is a zero-write no-op. Otherwise it
  plans first (so corrupt input writes nothing at all), then commits every row, the queue meta and finally
  ``prog_meta['records_migrated_at']`` in ONE ``Store.write("prog")`` transaction. Strictly after that commit it
  archives each source to ``*.pre-w4b-migrated`` and rewrites the card caches without their local sections, so the
  retired JSON/JSONL stores stop existing only once SQLite positively holds them.
- ``verify_parity(store, settings, *, plan=None)``: compares the store against the plan (or against the archives when
  no plan is given) and reports ``{"ok", "errors", "mismatches", "checked"}``.

This is the only production module allowed to read ``program-seals.jsonl``, ``seal-queue.json`` or the local
sections inside ``program-cards/*.json``.
"""
from __future__ import annotations

from collections.abc import Mapping
import base64
import hashlib
import json
import math
import os
from pathlib import Path
import re
import time
from typing import Any

from .schema import SEAL_REQUEST_ACTIONS, SEAL_REQUEST_STATES
from .store import MIGRATED_KEY, QUEUE_META_KEY, ProgError, ProgInvalidRecord, ProgRecords, _dump

LOCAL_KEYS = ("stop", "waits", "milestones", "resumed_at", "resumed_how")
_CARD = re.compile(r"[A-Z0-9]{6}\.json")
_CORE = re.compile(r"^[A-Z0-9]{6}$")
_AP = re.compile(r"^\[ap:[A-Z0-9]{6}\]$")
ARCHIVE_SUFFIX = ".pre-w4b-migrated"


# ------------------------------------------------------------------ validation


def _epoch(value: Any, what: str, *, optional: bool = False) -> float | None:
    if value is None and optional:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ProgInvalidRecord(f"{what} is epoch seconds, not {value!r}")
    return float(value)


def _validate_local(core: str, local: Mapping[str, Any]) -> None:
    """Validate a card's local sections exactly as ``ProgramCards`` writes them; any damage is named."""
    resumed_at = local.get("resumed_at")
    if resumed_at is not None:
        _epoch(resumed_at, f"{core}'s resumed_at")
    if local.get("resumed_how") not in (None, "accepted", "delivery"):
        raise ProgInvalidRecord(f"{core}'s resumed_how is accepted, delivery or None, not {local.get('resumed_how')!r}")
    if "stop" in local:
        stop = local["stop"]
        if (not isinstance(stop, Mapping) or type(stop.get("anchor")) is not int
                or type(stop.get("stops")) is not int or not isinstance(stop.get("identity"), list)
                or not isinstance(stop.get("ended"), (Mapping, type(None)))
                or isinstance(stop.get("last_at"), bool)
                or not isinstance(stop.get("last_at"), (int, float))):
            raise ProgInvalidRecord(f"{core}'s stop is not a Stop; nothing migrated")
        if stop.get("ended") is not None:
            _validate_ending(stop["ended"], f"{core}'s stop ended")
    for key in ("waits", "milestones"):
        if key not in local:
            continue
        items = local[key]
        if not isinstance(items, list) or not all(isinstance(item, Mapping) for item in items):
            raise ProgInvalidRecord(f"{core}'s typed {key} are not a list of records; nothing migrated")
        for item in items:
            if key == "waits" and not (isinstance(item.get("id"), str) and item["id"].strip()):
                raise ProgInvalidRecord(f"{core}'s wait has no id: {dict(item)!r}")
            if key == "waits" and item.get("ended") is not None:
                _validate_ending(item["ended"], f"{core}'s wait ended")
    for item in local.get("milestones") or []:
        _epoch(item.get("at"), f"{core}'s milestone at")


def _validate_ending(value: Any, what: str) -> None:
    if not isinstance(value, Mapping):
        raise ProgInvalidRecord(f"{what} is an ending record, not {value!r}")
    if not isinstance(value.get("why"), str) or not value["why"].strip():
        raise ProgInvalidRecord(f"{what} has no why")
    _epoch(value.get("at"), f"{what}'s at", optional=True)
    if value.get("ref") is not None and not isinstance(value.get("ref"), str):
        raise ProgInvalidRecord(f"{what}'s ref is a handle or None")


def _entry_ok(value: Any) -> bool:
    """The seal ledger's own line rule (``oc_seal_ledger._entry``): the shape the retired file had to keep."""
    return (isinstance(value, dict) and isinstance(value.get("core"), str)
            and re.fullmatch(r"[A-Z0-9]{6}", value["core"]) is not None
            and type(value.get("sealed_at")) in (int, float)
            and type(value.get("at")) in (int, float)
            and value.get("by") in ("oc_seal", "backfill")
            and value.get("outcome", "completed") in ("completed", "stopped")
            and value.get("state", "sealed") in ("sealed", "reopened")
            and (value.get("seal") is None
                 or (isinstance(value.get("seal"), str) and re.fullmatch(r"\[ap:[A-Z0-9]{6}\]", value["seal"]))))


def _transition(value: Mapping[str, Any]) -> dict[str, Any]:
    return {"at": int(value["at"]), "state": value.get("state", "sealed"),
            "sealed_at": int(value["sealed_at"]), "seal": value.get("seal"), "by": value.get("by"),
            "via": value.get("via"), "outcome": value.get("outcome", "completed")}


def _seal_row(core: str, history: list[dict[str, Any]]) -> dict[str, Any]:
    latest = history[-1]
    body = {"core": core, "sealed_at": latest["sealed_at"], "seal": latest["seal"], "by": latest["by"],
            "at": latest["at"], "via": latest["via"], "outcome": latest["outcome"],
            "state": latest["state"], "history": history}
    return {"body": body, "subkind": latest["outcome"],
            "opened_at": float(history[0]["sealed_at"]) / 1000.0,
            "ended_at": (float(latest["at"]) / 1000.0 if latest["state"] == "reopened" else None),
            "ending": latest["state"]}


# ------------------------------------------------------------------ planning


def _extract_local(card: Mapping[str, Any]) -> dict[str, Any]:
    """A card's local sections as ``ProgRecords.card_locals`` reads them back: an absent or ``None`` resumed_how is
    not a value, while every other present section (valid or not) reaches ``_validate_local`` unchanged."""
    local: dict[str, Any] = {}
    for key in LOCAL_KEYS:
        if key not in card:
            continue
        if key == "resumed_how" and card[key] is None:
            continue
        local[key] = card[key]
    return local


def _plan_cards(folder: Path) -> dict[str, dict[str, Any]]:
    plan: dict[str, dict[str, Any]] = {}
    if not folder.is_dir():
        return plan
    for path in sorted(folder.iterdir()):
        if not path.is_file() or _CARD.fullmatch(path.name) is None:
            continue
        raw = path.read_bytes()
        try:
            card = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as error:
            raise ProgInvalidRecord(f"{path.name} is not readable JSON: {error}") from None
        if not isinstance(card, dict):
            raise ProgInvalidRecord(f"{path.name} is not a card record")
        core = path.stem
        if not _CORE.fullmatch(core):
            raise ProgInvalidRecord(f"{path.name} names no [A-Z0-9]{6} core")
        local = _extract_local(card)
        _validate_local(core, local)
        cache = {key: value for key, value in card.items() if key not in LOCAL_KEYS}
        plan[core] = {"path": str(path), "archive": str(path) + ARCHIVE_SUFFIX, "core": core,
                      "local": local, "payload_b64": base64.b64encode(raw).decode("ascii"),
                      "stripped": json.dumps(cache, ensure_ascii=False, indent=1) + "\n"}
    return plan


def _plan_seals(path: Path) -> dict[str, Any]:
    plan: dict[str, Any] = {"path": str(path), "archive": str(path) + ARCHIVE_SUFFIX, "exists": path.exists(),
                            "cores": {}}
    if not path.exists():
        return plan
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        raise ProgInvalidRecord(f"{path.name} is unreadable: {error}") from None
    histories: dict[str, list[dict[str, Any]]] = {}
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except ValueError as error:
            raise ProgInvalidRecord(f"{path.name} line {number} is not JSON: {error}") from None
        if not _entry_ok(value):
            raise ProgInvalidRecord(f"{path.name} line {number} is not a well-formed seal entry: {value!r}")
        histories.setdefault(value["core"], []).append(_transition(value))
    for core, history in histories.items():
        plan["cores"][core] = _seal_row(core, history)
    return plan


def _plan_queue(path: Path) -> dict[str, Any]:
    plan: dict[str, Any] = {"path": str(path), "archive": str(path) + ARCHIVE_SUFFIX, "exists": path.exists(),
                            "entries": [], "paused": None, "deadlines": 0, "docks": 0}
    if not path.exists():
        return plan
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ProgInvalidRecord(f"{path.name} is not readable JSON: {error}") from None
    if not isinstance(payload, dict):
        raise ProgInvalidRecord(f"{path.name} is not a seal-queue document")
    entries = payload.get("entries", [])
    if not isinstance(entries, list) or not all(isinstance(entry, dict) for entry in entries):
        raise ProgInvalidRecord(f"{path.name} entries are not a list of records")
    for entry in entries:
        if not (isinstance(entry.get("id"), str) and entry["id"].strip()):
            raise ProgInvalidRecord(f"{path.name} has an entry without an id: {entry!r}")
        if not (isinstance(entry.get("core"), str) and _CORE.fullmatch(entry["core"])):
            raise ProgInvalidRecord(f"{path.name} entry {entry['id']} names no six-character core")
        if entry.get("state") not in SEAL_REQUEST_STATES:
            raise ProgInvalidRecord(f"{path.name} entry {entry['id']} has state {entry.get('state')!r}")
        if entry.get("action") is not None and entry.get("action") not in SEAL_REQUEST_ACTIONS:
            raise ProgInvalidRecord(f"{path.name} entry {entry['id']} has action {entry.get('action')!r}")
    plan.update(entries=[dict(entry) for entry in entries], paused=payload.get("paused"),
                deadlines=int(payload.get("deadlines") or 0), docks=int(payload.get("docks") or 0))
    return plan


def plan_migration(store, settings, *, now: float | None = None) -> dict:
    """Read every legacy program store whole and return the exact rows to insert; zero writes, zero file changes."""
    stamp = float(time.time()) if now is None else float(now)
    return {"now": stamp,
            "cards": _plan_cards(Path(settings.mark_path("cards"))),
            "seals": _plan_seals(Path(settings.mark_path("seals"))),
            "queue": _plan_queue(Path(settings.app_marks_dir) / "seal-queue.json")}


def summarize_plan(plan: Mapping[str, Any]) -> dict[str, Any]:
    """Concise, 100% JSON-serializable dry-run summary (zero raw bytes) for ``oc.sh room prog migrate --dry-run``."""
    return {
        "ok": True,
        "dry_run": True,
        "now": plan.get("now"),
        "cards": len(plan["cards"]),
        "card_cores": sorted(plan["cards"]),
        "seals": len(plan["seals"]["cores"]),
        "seals_exists": bool(plan["seals"].get("exists")),
        "queue": len(plan["queue"]["entries"]),
        "queue_exists": bool(plan["queue"].get("exists")),
        "corrupt": 0,
    }


# ------------------------------------------------------------------ applying


def _milestone_id(item: Mapping[str, Any]) -> str:
    stamp = _epoch(item.get("at"), "milestone at")
    evidence = [item.get("name"), item.get("on"), item.get("record"), stamp, item.get("revision")]
    return hashlib.sha256(json.dumps(evidence, separators=(",", ":")).encode("utf-8")).hexdigest()[:16]


def _insert(tx, program: str, kind: str, record_id: str, *, subkind, opened_at, ended_at, ending, due_at, body,
            stamp: float) -> None:
    tx.execute("INSERT INTO prog_records(program, kind, id, subkind, opened_at, ended_at, ending, due_at, body, "
               "updated_at, version) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)",
               (program, kind, record_id, subkind, opened_at, ended_at, ending, due_at, _dump(body), stamp))


def _retire(plan: Mapping[str, Any]) -> None:
    """Strictly after the SQLite commit: archive every source (never overwriting an existing archive) and strip
    the card caches."""
    for item in plan["cards"].values():
        path, archive = Path(item["path"]), Path(item["archive"])
        if not archive.exists():
            raw = base64.b64decode(item["payload_b64"]) if "payload_b64" in item else item["payload"]
            _atomic_write(archive, raw)
        _atomic_write(path, item["stripped"].encode("utf-8"))
    for key in ("seals", "queue"):
        source = plan[key]
        if source.get("exists"):
            src, dst = Path(source["path"]), Path(source["archive"])
            if src.exists():
                if not dst.exists():
                    os.replace(src, dst)
                else:
                    src.unlink()


def _retire_pending(settings) -> dict[str, int]:
    """Idempotently finish retiring any legacy sources still sitting on disk after a committed import.

    Performs ZERO SQLite writes and NEVER overwrites an existing ``*.pre-w4b-migrated`` archive.
    """
    retired = {"cards": 0, "seals": 0, "queue": 0}
    cards_folder = Path(settings.mark_path("cards"))
    if cards_folder.is_dir():
        for path in sorted(cards_folder.iterdir()):
            if not path.is_file() or _CARD.fullmatch(path.name) is None:
                continue
            raw = path.read_bytes()
            try:
                card = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError) as error:
                raise ProgInvalidRecord(f"{path.name} is not readable JSON: {error}") from None
            if not isinstance(card, dict):
                raise ProgInvalidRecord(f"{path.name} is not a card record")
            if not any(key in card for key in LOCAL_KEYS):
                continue
            archive = Path(str(path) + ARCHIVE_SUFFIX)
            if not archive.exists():
                _atomic_write(archive, raw)
            cache = {key: value for key, value in card.items() if key not in LOCAL_KEYS}
            stripped = json.dumps(cache, ensure_ascii=False, indent=1) + "\n"
            _atomic_write(path, stripped.encode("utf-8"))
            retired["cards"] += 1
    seals_path = Path(settings.mark_path("seals"))
    if seals_path.is_file():
        archive = Path(str(seals_path) + ARCHIVE_SUFFIX)
        if not archive.exists():
            os.replace(seals_path, archive)
        else:
            seals_path.unlink()
        retired["seals"] += 1
    queue_path = Path(settings.app_marks_dir) / "seal-queue.json"
    if queue_path.is_file():
        archive = Path(str(queue_path) + ARCHIVE_SUFFIX)
        if not archive.exists():
            os.replace(queue_path, archive)
        else:
            queue_path.unlink()
        retired["queue"] += 1
    return retired


def _atomic_write(path: Path, payload: bytes) -> None:
    tmp = path.with_name(f".{path.name}.w4b-tmp-{os.getpid()}")
    try:
        tmp.write_bytes(payload)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


# @beacon[
#   id=prog@apply_migration,
#   slice_labels=opc-program-core,opc-engine,
#   kind=ast,
#   comment=One-time atomic cutover importer from legacy program cards, seal ledger and seal queue into prog_records/prog_meta: preserves pre-U04 absent resumed_how, float-normalizes milestone ids, writes JSON-safe byte-exact plans, finishes interrupted post-commit retirement idempotently with zero SQLite writes and no archive overwrite, and fails non-vacuously in verify_parity.,
# ]
def apply_migration(store, settings, *, plan: dict | None = None, now: float | None = None) -> dict:
    """Import every legacy store in ONE ``Store.write("prog")`` transaction, then retire the originals."""
    owner = ProgRecords(store)
    if owner.is_migrated():
        retired = _retire_pending(settings)
        return {"ok": True, "already_migrated": True, "cards": 0, "seals": 0, "queue": 0, "retired": retired}
    plan = plan_migration(store, settings, now=now) if plan is None else plan
    ProgRecords.ensure(store)
    stamp = float(plan.get("now") if plan.get("now") is not None else (time.time() if now is None else now))
    with store.write("prog") as tx:
        for core, item in plan["cards"].items():
            program = f"[ap:{core}]"
            local = item["local"]
            if local.get("resumed_at") is not None:
                how = local.get("resumed_how")
                body: dict[str, Any] = {"resumed_at": local["resumed_at"]}
                if how is not None:
                    body["resumed_how"] = how
                _insert(tx, program, "resume", "current", subkind=how, opened_at=float(local["resumed_at"]),
                        ended_at=None, ending=how, due_at=None, body=body, stamp=stamp)
            if "stop" in local:
                stop = local["stop"]
                ended = stop.get("ended")
                _insert(tx, program, "stop", "current", subkind=None, opened_at=float(stop["last_at"]),
                        ended_at=(float(ended["at"]) if ended and ended.get("at") is not None else None),
                        ending=(ended.get("why") if ended else None), due_at=None, body=dict(stop), stamp=stamp)
            for wait in local.get("waits") or []:
                ended = wait.get("ended") or None
                _insert(tx, program, "wait", str(wait["id"]), subkind=wait.get("wait_kind") or "decision",
                        opened_at=float(wait.get("since") or 0.0),
                        ended_at=(float(ended["at"]) if ended and ended.get("at") is not None else None),
                        ending=(ended.get("why") if ended else None),
                        due_at=(float(wait["due_at"]) if wait.get("due_at") is not None else None),
                        body=dict(wait), stamp=stamp)
            for milestone in local.get("milestones") or []:
                _insert(tx, program, "milestone", _milestone_id(milestone), subkind=None,
                        opened_at=float(milestone.get("at") or 0.0), ended_at=None, ending="recorded",
                        due_at=None, body=dict(milestone), stamp=stamp)
        for core, item in plan["seals"]["cores"].items():
            _insert(tx, f"[ap:{core}]", "seal", "current", subkind=item["subkind"],
                    opened_at=item["opened_at"], ended_at=item["ended_at"], ending=item["ending"], due_at=None,
                    body=item["body"], stamp=stamp)
        for entry in plan["queue"]["entries"]:
            _insert(tx, f"[ap:{entry['core']}]", "seal_request", str(entry["id"]),
                    subkind=entry.get("action"), opened_at=float(entry.get("queued_at") or 0.0),
                    ended_at=entry.get("ended_at"), ending=entry.get("state"),
                    due_at=float(entry.get("not_before") or 0.0), body=dict(entry), stamp=stamp)
        if plan["queue"]["exists"]:
            tx.execute("INSERT OR REPLACE INTO prog_meta(key, value, updated_at) VALUES (?, ?, ?)",
                       (QUEUE_META_KEY, _dump({"paused": plan["queue"]["paused"],
                                               "deadlines": plan["queue"]["deadlines"],
                                               "docks": plan["queue"]["docks"]}), stamp))
        tx.execute("INSERT OR REPLACE INTO prog_meta(key, value, updated_at) VALUES (?, ?, ?)",
                   (MIGRATED_KEY, str(float(stamp)), stamp))
    _retire(plan)
    return {"ok": True, "already_migrated": False, "migrated_at": stamp,
            "cards": len(plan["cards"]), "seals": len(plan["seals"]["cores"]),
            "queue": len(plan["queue"]["entries"])}


# ------------------------------------------------------------------ parity


def _plan_from_archives(settings) -> dict[str, Any]:
    """The same plan shape, read back from the ``*.pre-w4b-migrated`` archives (post-cutover verification)."""
    cards_folder = Path(settings.mark_path("cards"))
    cards: dict[str, dict[str, Any]] = {}
    if cards_folder.is_dir():
        # Scan the archives themselves: a deleted rebuildable card cache must not blind archive discovery.
        for path in sorted(cards_folder.iterdir()):
            if not path.name.endswith(ARCHIVE_SUFFIX):
                continue
            card_name = path.name[:-len(ARCHIVE_SUFFIX)]
            if _CARD.fullmatch(card_name) is None:
                continue
            core = card_name[:-5]
            card = json.loads(path.read_text(encoding="utf-8"))
            cards[core] = {"core": core, "path": str(cards_folder / card_name), "local": _extract_local(card)}
    seals_path = Path(str(settings.mark_path("seals")) + ARCHIVE_SUFFIX)
    seals: dict[str, Any] = {"cores": {}, "exists": seals_path.is_file()}
    if seals_path.is_file():
        histories: dict[str, list[dict[str, Any]]] = {}
        for line in seals_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                histories.setdefault(json.loads(line)["core"], []).append(_transition(json.loads(line)))
        seals["cores"] = {core: _seal_row(core, history) for core, history in histories.items()}
    queue_path = Path(settings.app_marks_dir) / ("seal-queue.json" + ARCHIVE_SUFFIX)
    queue: dict[str, Any] = {"entries": [], "paused": None, "deadlines": 0, "docks": 0, "exists": queue_path.exists()}
    if queue_path.is_file():
        payload = json.loads(queue_path.read_text(encoding="utf-8"))
        queue.update(entries=[dict(entry) for entry in payload.get("entries", [])],
                     paused=payload.get("paused"), deadlines=int(payload.get("deadlines") or 0),
                     docks=int(payload.get("docks") or 0))
    return {"cards": cards, "seals": seals, "queue": queue}


def _unretired_sources(settings) -> list[str]:
    """Legacy sources a committed import has not retired yet: cards still holding local sections, seals, queue."""
    pending: list[str] = []
    cards_folder = Path(settings.mark_path("cards"))
    if cards_folder.is_dir():
        for path in sorted(cards_folder.iterdir()):
            if not path.is_file() or _CARD.fullmatch(path.name) is None:
                continue
            try:
                card = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, ValueError) as error:
                pending.append(f"card source {path.name} is not readable JSON: {error}")
                continue
            if not isinstance(card, dict):
                pending.append(f"card source {path.name} is not a card record")
                continue
            if any(key in card for key in LOCAL_KEYS):
                pending.append(f"card source {path.name} still holds local sections")
    seals_path = Path(settings.mark_path("seals"))
    if seals_path.is_file():
        pending.append(f"seal ledger {seals_path.name} still exists")
    queue_path = Path(settings.app_marks_dir) / "seal-queue.json"
    if queue_path.is_file():
        pending.append(f"seal queue {queue_path.name} still exists")
    return pending


def verify_parity(store, settings, *, plan: dict | None = None) -> dict:
    """Compare the store against the plan (or its archives): the importer's own receipt."""
    from_archives = plan is None
    plan = _plan_from_archives(settings) if from_archives else plan
    errors: list[str] = []
    mismatches: list[dict[str, Any]] = []
    if from_archives:
        errors.extend(_unretired_sources(settings))
        try:
            ProgRecords.require_migrated(store)
        except ProgError:
            pass
        else:
            card_rows = int(store.read(
                "SELECT COUNT(*) FROM prog_records WHERE kind IN ('wait', 'milestone', 'stop', 'resume')"
            )[0][0])
            if card_rows > 0 and len(plan["cards"]) == 0:
                errors.append(f"card archives missing for {card_rows} migrated card-local row(s) in prog_records")
            seal_rows = int(store.read("SELECT COUNT(*) FROM prog_records WHERE kind = 'seal'")[0][0])
            if seal_rows > 0 and len(plan["seals"]["cores"]) == 0:
                errors.append(f"seal archive missing for {seal_rows} migrated seal row(s) in prog_records")
            queue_rows = int(store.read("SELECT COUNT(*) FROM prog_records WHERE kind = 'seal_request'")[0][0])
            if queue_rows > 0 and not plan["queue"].get("exists"):
                errors.append(f"seal-queue archive missing for {queue_rows} migrated seal_request row(s) "
                              "in prog_records")
    for core, item in plan["cards"].items():
        expected = item["local"]
        try:
            actual = ProgRecords.card_locals(store, f"[ap:{core}]")
        except ProgError as error:
            errors.append(f"{core}: {error}")
            continue
        if actual != expected:
            mismatches.append({"program": f"[ap:{core}]", "field": "card_locals", "expected": expected,
                               "actual": actual})
    for core, item in plan["seals"]["cores"].items():
        expected = item["body"]
        try:
            actual = ProgRecords.seal_get(store, f"[ap:{core}]")
        except ProgError as error:
            errors.append(f"{core}: {error}")
            continue
        if actual is None:
            mismatches.append({"program": f"[ap:{core}]", "field": "seal", "expected": expected, "actual": None})
            continue
        for field in ("sealed_at", "seal", "state", "outcome"):
            if actual.get(field) != expected.get(field):
                mismatches.append({"program": f"[ap:{core}]", "field": f"seal.{field}",
                                   "expected": expected.get(field), "actual": actual.get(field)})
        if [entry.get("at") for entry in actual.get("history") or []] != [entry["at"] for entry in expected["history"]]:
            mismatches.append({"program": f"[ap:{core}]", "field": "seal.history",
                               "expected": expected["history"], "actual": actual.get("history")})
    try:
        status = ProgRecords.seal_queue_status(store)
    except ProgError as error:
        errors.append(f"seal queue: {error}")
        status = None
    if status is not None:
        if status["entries"] != plan["queue"]["entries"]:
            mismatches.append({"field": "seal_queue.entries", "expected": plan["queue"]["entries"],
                               "actual": status["entries"]})
        if (status["paused"], status["deadlines"], status["docks"]) != (
                plan["queue"]["paused"], plan["queue"]["deadlines"], plan["queue"]["docks"]):
            mismatches.append({"field": "seal_queue.meta",
                               "expected": [plan["queue"]["paused"], plan["queue"]["deadlines"],
                                            plan["queue"]["docks"]],
                               "actual": [status["paused"], status["deadlines"], status["docks"]]})
    return {"ok": not errors and not mismatches, "errors": errors, "mismatches": mismatches,
            "checked": {"cards": len(plan["cards"]), "seals": len(plan["seals"]["cores"]),
                        "queue": len(plan["queue"]["entries"])}}
