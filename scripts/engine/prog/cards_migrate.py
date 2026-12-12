"""The one-time, fail-closed cutover importer for the legacy program-cards caches (Tail Packet 3 §3.2).

What a caller learns:

- ``migrate(store, *, cards_dir=None, map_file=None, apply=False, verify=False, now=None)`` reads every
  ``program-cards/*.json`` cache and classifies its prose Owed lines exactly once, here. ``apply=True`` ensures
  ``prog.cards``, ``prog.reports`` and ``prog.rows`` first, then commits every card, Owed item, owner row and
  ``prog_cards_meta['migrated_at']`` inside ONE literal ``"prog"`` transaction; ``apply=False`` is a dry run.
- An Owed line must carry a leading ``<owners>: <text>`` prefix whose every ``+`` / ``/`` / ``&`` / ``,`` token is a
  closed owed actor, or an explicit ``--map-file`` entry keyed by the verbatim line. An unknown owner, a missing
  prefix or empty text raises ``UnparseableOwedItem`` BEFORE any SQLite write: no row lands and ``migrated_at`` is
  never stamped (the schema step alone has run, so the empty tables exist).
- A seal-only directive (``seal it once ready`` and its siblings) is classified ``action_kind = 'seal_only'``; other
  lines are deterministically ``decision``, ``review`` or ``action``. Owed ids are stable ``migrated-NNN`` values, so
  a repeated run upserts the same rows instead of duplicating them.
- Every commit emits its ``prog.card_changed`` / ``prog.owed_changed`` fact with ``source='legacy_migrate'`` inside
  that same transaction.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import time
from typing import Any, Iterable, Mapping

import actors_vocab

from ..store import ProgInvalidRecord, Store
from . import cards, reports, rows
from .cards import CardsStore, program_handle

# The legacy seal-only directive grammar, quarantined to this one importer (live code reads prog_owed.action_kind).
_SEAL_ONLY_RE = re.compile(
    r"^seal\b(?:\s+(?:it|this(?:\s+program)?))?"
    r"(?:\s+(?:(?:in|from)\s+(?:the\s+)?(?:manager\s+)?app|(?:once|when|if)\s+ready|now))?"
    r"(?:\s*\([^)]*\))?[\s.!?]*$",
    re.IGNORECASE,
)
_OWNER_SPLIT = re.compile(r"\s*[+/&,]\s*")
_OWNER_PREFIX = re.compile(r"^\s*([^:]+?)\s*:\s*(.*)$", re.DOTALL)
_DECISION_WORDS = re.compile(r"\b(?:decide|choose|approve|pick|rule on)\b", re.IGNORECASE)
_REVIEW_WORDS = re.compile(r"\b(?:review|check|inspect|read)\b", re.IGNORECASE)


class UnparseableOwedItem(ProgInvalidRecord):
    """A legacy Owed line has no closed actor prefix, names an unknown owner, or carries no text after its colon."""


def default_cards_dir() -> Path:
    """The live caches' folder: ``$XDG_STATE_HOME/opencode-companion/program-cards`` (or ``~/.local/state``)."""
    state = os.environ.get("XDG_STATE_HOME")
    root = Path(state) if state else Path.home() / ".local" / "state"
    return root / "opencode-companion" / "program-cards"


def _number(value: Any, field: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ProgInvalidRecord(f"{field} must be epoch seconds, not {value!r}")
    return float(value)


def _text_or_none(value: Any, field: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ProgInvalidRecord(f"{field} must be a non-empty string, not {value!r}")
    return value.strip()


def _overrides(map_file: Path | str | None) -> dict[str, dict[str, Any]]:
    """The explicit ``--map-file`` entries: verbatim legacy line → its typed replacement."""
    if map_file is None:
        return {}
    source = Path(map_file)
    try:
        data = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ProgInvalidRecord(f"{source}: unreadable --map-file ({error})") from None
    if not isinstance(data, dict):
        raise ProgInvalidRecord(f"{source}: the --map-file holds one object keyed by Owed line")
    for key, value in data.items():
        if not isinstance(key, str) or not isinstance(value, dict):
            raise ProgInvalidRecord(f"{source}: each --map-file entry maps one string to an object")
    return data


def _documents(folder: Path) -> list[tuple[Path, dict[str, Any]]]:
    """Every ``*.json`` card cache, in file-name order; a missing folder is an empty import."""
    if not folder.exists():
        return []
    if not folder.is_dir():
        raise ProgInvalidRecord(f"{folder} is not a directory of program-cards JSON files")
    documents: list[tuple[Path, dict[str, Any]]] = []
    for path in sorted(folder.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise ProgInvalidRecord(f"{path}: unreadable card JSON ({error})") from None
        if not isinstance(data, dict):
            raise ProgInvalidRecord(f"{path}: one card file holds one JSON object")
        documents.append((path, data))
    return documents


def _program_of(document: Mapping[str, Any], source: Path) -> str:
    for key in ("program", "root", "core"):
        value = document.get(key)
        if isinstance(value, str) and value.strip():
            return program_handle(value)
    raise ProgInvalidRecord(f"{source}: the card carries no program/root/core identity")


def _owners(prefix: str, *, source: Path, item: str) -> tuple[str, ...]:
    tokens = [token for token in _OWNER_SPLIT.split(prefix.strip()) if token.strip()]
    if not tokens:
        raise UnparseableOwedItem(f"{source}: Owed item {item!r} has no owner prefix")
    unknown = [token for token in tokens if token.strip().lower() not in actors_vocab.OWED_ACTORS]
    if unknown:
        raise UnparseableOwedItem(
            f"{source}: Owed item {item!r} names {unknown[0]!r}, which is not one of "
            f"{', '.join(sorted(actors_vocab.OWED_ACTORS))}; fix the line or map it with --map-file")
    return actors_vocab.normalize_owed_owners(tokens)


def _classify(text: str) -> str:
    """The deterministic action kind of one prose directive (seal-only wins over the verb words)."""
    if _SEAL_ONLY_RE.match(text.strip()):
        return "seal_only"
    if _DECISION_WORDS.search(text):
        return "decision"
    if _REVIEW_WORDS.search(text):
        return "review"
    return "action"


def _owed_item(item: Any, *, source: Path, index: int,
               overrides: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """One legacy Owed line as ``{owed_id, action_kind, text, owners, urgency}``, or ``UnparseableOwedItem``."""
    if not isinstance(item, str) or not item.strip():
        raise UnparseableOwedItem(f"{source}: Owed item {item!r} is not a non-empty string")
    override = overrides.get(item)
    if override is not None:
        owners = actors_vocab.normalize_owed_owners(override.get("owners") or ())
        action_kind = override.get("action_kind") or "action"
        if action_kind not in cards.OWED_ACTION_KINDS:
            raise ProgInvalidRecord(
                f"{source}: the --map-file action_kind {action_kind!r} for {item!r} is not one of "
                f"{', '.join(cards.OWED_ACTION_KINDS)}")
        urgency = override.get("urgency") or "batch"
        if urgency not in cards.OWED_URGENCIES:
            raise ProgInvalidRecord(
                f"{source}: the --map-file urgency {urgency!r} for {item!r} is not one of "
                f"{', '.join(cards.OWED_URGENCIES)}")
        text = _text_or_none(override.get("text"), "mapped text")
        if text is None:
            match = _OWNER_PREFIX.match(item)
            text = (match.group(2).strip() if match else item.strip())
        if not text:
            raise UnparseableOwedItem(f"{source}: Owed item {item!r} maps to no text")
        return {"owed_id": f"migrated-{index:03d}", "action_kind": action_kind, "text": text,
                "owners": owners, "urgency": urgency}

    match = _OWNER_PREFIX.match(item)
    if not match:
        raise UnparseableOwedItem(
            f"{source}: Owed item {item!r} has no '<owners>: <text>' prefix; fix the line or map it with --map-file")
    rest = match.group(2).strip()
    if not rest:
        raise UnparseableOwedItem(f"{source}: Owed item {item!r} carries no text after its owner prefix")
    owners = _owners(match.group(1), source=source, item=item)
    return {"owed_id": f"migrated-{index:03d}", "action_kind": _classify(rest), "text": rest,
            "owners": owners, "urgency": "batch"}


def _card_record(document: Mapping[str, Any], *, source: Path, now: float,
                 overrides: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """One card file as the typed record the one transaction writes."""
    program = _program_of(document, source)
    kind = document.get("kind") if document.get("kind") in cards.CARD_KINDS else "full"

    card_ap = document.get("card_ap")
    card_ap = card_ap.strip() if isinstance(card_ap, str) and card_ap.strip() else None
    if card_ap is not None:
        try:
            card_ap = cards.anchor_point(card_ap, "card_ap")
        except ProgInvalidRecord:
            card_ap = None   # a legacy UUID in that slot is not an AP; the column stays NULL.

    purpose = document.get("purpose")
    purpose_text = None
    purpose_rev = None
    purpose_why = None
    purpose_at = None
    purpose_by = None
    if isinstance(purpose, dict):
        purpose_text = _text_or_none(purpose.get("text"), "purpose text")
        purpose_rev = purpose.get("rev") if isinstance(purpose.get("rev"), int) else None
        why = purpose.get("why")
        purpose_why = why if why in cards.PURPOSE_WHYS else None
        purpose_at = _number(purpose.get("at"), "purpose at")
        purpose_by = _text_or_none(purpose.get("by"), "purpose by")
    elif isinstance(purpose, str) and purpose.strip():
        purpose_text = purpose.strip()

    progress = document.get("progress")
    progress_text = progress_at = progress_by = None
    if isinstance(progress, dict):
        progress_text = _text_or_none(progress.get("text"), "progress text")
        progress_at = _number(progress.get("at"), "progress at")
        progress_by = _text_or_none(progress.get("by"), "progress by")
    elif isinstance(progress, str) and progress.strip():
        progress_text = progress.strip()

    result = document.get("result")
    result_state = result_text = result_at = result_by = None
    if isinstance(result, dict):
        state = result.get("state")
        result_state = state if state in cards.RESULT_STATES else None
        result_text = _text_or_none(result.get("text"), "result text")
        result_at = _number(result.get("at"), "result at")
        result_by = _text_or_none(result.get("by"), "result by")
    elif isinstance(result, str) and result.strip():
        result_text = result.strip()

    owed: list[dict[str, Any]] = []
    raw_owed = document.get("owed")
    items: Iterable[Any] = ()
    owed_at = None
    if isinstance(raw_owed, dict):
        items = raw_owed.get("items") or ()
        owed_at = _number(raw_owed.get("at"), "owed at")
    elif isinstance(raw_owed, list):
        items = raw_owed
    if isinstance(items, str):
        raise ProgInvalidRecord(f"{source}: owed.items is a list of lines, not one string")
    for index, item in enumerate(items, 1):
        owed.append(_owed_item(item, source=source, index=index, overrides=overrides))

    updated_at = _number(document.get("written_at"), "written_at")
    return {
        "program": program,
        "card_ap": card_ap,
        "kind": kind,
        "purpose": {"text": purpose_text, "rev": purpose_rev, "why": purpose_why,
                    "at": purpose_at if purpose_at is not None else now,
                    "by": purpose_by},
        "progress": {"text": progress_text, "at": progress_at if progress_at is not None else now,
                     "by": progress_by},
        "result": {"state": result_state, "text": result_text,
                   "at": result_at if result_at is not None else now, "by": result_by},
        "owed": owed,
        "owed_at": owed_at if owed_at is not None else now,
        "updated_at": updated_at if updated_at is not None else now,
    }


def _write_card(tx: Any, record: Mapping[str, Any], stamp: float) -> None:
    """Insert or upsert one card record and its Owed rows inside the caller's one transaction."""
    program = record["program"]
    purpose = record["purpose"]
    progress = record["progress"]
    result = record["result"]
    tx.execute(
        "INSERT INTO prog_cards(program, card_ap, kind, purpose_text, purpose_rev, purpose_why, purpose_at, "
        "purpose_by, progress_text, progress_at, progress_by, result_state, result_text, result_report_ap, "
        "result_no_report_reason, result_at, result_by, updated_at, version) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, ?, ?, ?, 1) "
        "ON CONFLICT(program) DO UPDATE SET card_ap = excluded.card_ap, kind = excluded.kind, "
        "purpose_text = excluded.purpose_text, purpose_rev = excluded.purpose_rev, "
        "purpose_why = excluded.purpose_why, purpose_at = excluded.purpose_at, purpose_by = excluded.purpose_by, "
        "progress_text = excluded.progress_text, progress_at = excluded.progress_at, "
        "progress_by = excluded.progress_by, result_state = excluded.result_state, "
        "result_text = excluded.result_text, result_at = excluded.result_at, result_by = excluded.result_by, "
        "updated_at = excluded.updated_at, version = prog_cards.version + 1",
        (program, record["card_ap"], record["kind"], purpose["text"], purpose["rev"], purpose["why"],
         purpose["at"], purpose["by"], progress["text"], progress["at"], progress["by"], result["state"],
         result["text"], result["at"], result["by"], record["updated_at"]),
    )
    tx.event("prog.card_changed", program=program, subject=program,
             body={"source": "legacy_migrate", "kind": record["kind"], "version": 1})
    for item in record["owed"]:
        tx.execute(
            "INSERT INTO prog_owed(program, owed_id, action_kind, text, state, urgency, source_ref, "
            "created_at, updated_at, version) VALUES (?, ?, ?, ?, 'open', ?, 'program-cards', ?, ?, 1) "
            "ON CONFLICT(program, owed_id) DO UPDATE SET action_kind = excluded.action_kind, "
            "text = excluded.text, urgency = excluded.urgency, updated_at = excluded.updated_at, "
            "version = prog_owed.version + 1",
            (program, item["owed_id"], item["action_kind"], item["text"], item["urgency"],
             record["owed_at"], stamp),
        )
        tx.execute("DELETE FROM prog_owed_owners WHERE program = ? AND owed_id = ?", (program, item["owed_id"]))
        for actor in item["owners"]:
            tx.execute("INSERT INTO prog_owed_owners(program, owed_id, actor) VALUES (?, ?, ?)",
                       (program, item["owed_id"], actor))
        tx.event("prog.owed_changed", program=program, subject=item["owed_id"],
                 body={"source": "legacy_migrate", "owed_id": item["owed_id"], "state": "open",
                       "owners": list(item["owners"]), "version": 1})


def migrate(store: Store, *, cards_dir: Path | str | None = None, map_file: Path | str | None = None,
            apply: bool = False, verify: bool = False, now: float | None = None) -> dict[str, Any]:
    """Import every legacy card cache into ``prog.cards`` atomically, or report what is there.

    ``apply=True`` ensures the three schemas first (so the empty tables exist even when a line refuses the import),
    validates every file in memory, and only then opens ONE ``"prog"`` transaction that writes every card, Owed item,
    owner row and ``prog_cards_meta['migrated_at']``. Any unparseable or ambiguous Owed line raises
    ``UnparseableOwedItem`` before that transaction, leaving zero rows and no stamp.
    """
    folder = Path(cards_dir) if cards_dir is not None else default_cards_dir()
    overrides = _overrides(map_file)
    stamp_value = float(now) if now is not None else time.time()

    if apply:
        cards.ensure(store)
        reports.ensure(store)
        rows.ensure(store)

    documents = _documents(folder)
    records: list[dict[str, Any]] = []
    owners_of: dict[str, Path] = {}
    for source, document in documents:
        record = _card_record(document, source=source, now=stamp_value, overrides=overrides)
        if record["program"] in owners_of:
            raise ProgInvalidRecord(
                f"{source}: {record['program']} already has a card file at {owners_of[record['program']]}")
        owners_of[record["program"]] = source
        records.append(record)

    stamp: str | None = None
    if apply:
        stamp = str(float(stamp_value))
        with store.write("prog") as tx:
            for record in records:
                _write_card(tx, record, stamp_value)
            tx.execute("INSERT OR REPLACE INTO prog_cards_meta(key, value) VALUES (?, ?)",
                       (CardsStore.MIGRATED_KEY, stamp))

    migrated = CardsStore.is_migrated(store)
    summary: dict[str, Any] = {
        "applied": bool(apply),
        "cards": len(records),
        "owed": sum(len(record["owed"]) for record in records),
        "migrated_at": stamp,
        "cards_dir": str(folder),
        "migrated": migrated,
    }
    if verify:
        summary["verified"] = migrated
        summary["stored_cards"] = (
            int(store.read("SELECT COUNT(*) FROM prog_cards")[0][0]) if migrated else 0)
        summary["stored_owed"] = (
            int(store.read("SELECT COUNT(*) FROM prog_owed")[0][0]) if migrated else 0)
    return summary
