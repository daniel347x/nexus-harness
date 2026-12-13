"""The one-time, fail-closed cutover importer for program cards and active HTML reports (Tail Packet 3 §3.2).

What a caller learns:

- ``migrate(store, *, cards_dir=None, reports_source=None, map_file=None, apply=False, verify=False, now=None)``
  reads the Manager Library's card marks and the local nodes snapshot without Workflowy HTTP. An explicit
  ``cards_dir`` without ``reports_source`` never reads the host snapshot or artifact repository.
- ``apply=True`` admits ``prog.cards``, ``prog.reports`` and ``prog.rows``, then commits all validated cards,
  Owed owners, passive Seal requests, reports, links, briefs and ``migrated_at`` in ONE ``"prog"`` transaction.
  Missing card directories fail before schema admission; malformed legacy data never writes operational rows.
- An Owed line must carry a leading ``<owners>: <text>`` prefix whose every ``+`` / ``/`` / ``&`` / ``,`` token is a
  closed owed actor, or an explicit ``--map-file`` entry keyed by the verbatim line. An unknown owner, a missing
  prefix or empty text raises ``UnparseableOwedItem`` BEFORE any SQLite write: no row lands and ``migrated_at`` is
  never stamped (the schema step alone has run, so the empty tables exist).
- A seal-only directive (``seal it once ready`` and its siblings) is classified ``action_kind = 'seal_only'``; other
  lines are deterministically ``decision``, ``review`` or ``action``. Owed ids are stable ``migrated-NNN`` values, so
  a repeated run upserts the same rows instead of duplicating them.
- Report artifacts use ``oc_export.artifact_dir`` and canonical repo-relative POSIX paths, never the prose File
  line. Every recorded wall-clock stamp is Eastern; missing creation or opener facts are never invented.
- Every imported card, Owed item, and report emits its change fact with ``source='legacy_migrate'`` in that transaction.
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
import re
import time
from typing import Any, Iterable, Mapping
from zoneinfo import ZoneInfo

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
    """The existing Manager Library ``cards`` mark, not an XDG state cache."""
    import oc_history_settings
    return Path(oc_history_settings.load().mark_path("cards"))


def _number(value: Any, field: str) -> float | None:
    return cards._optional_epoch(value, field)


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
    """Every ``*.json`` card cache in file-name order; an absent directory is never an empty cutover."""
    if not folder.is_dir():
        raise ProgInvalidRecord(f"cards_dir_missing: {folder} is not a directory of program-cards JSON files")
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
    result_report_ap = result_no_report_reason = None
    if isinstance(result, dict):
        state = result.get("state")
        result_state = state if state in cards.RESULT_STATES else None
        result_text = _text_or_none(result.get("text"), "result text")
        result_at = _number(result.get("at"), "result at")
        result_by = _text_or_none(result.get("by"), "result by")
        if result.get("report") is not None:
            result_report_ap = cards.anchor_point(result["report"], "result.report")
        result_no_report_reason = _text_or_none(result.get("no_report"), "result.no_report")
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
    report_aps = []
    listed_reports = document.get("reports")
    if isinstance(listed_reports, Mapping):
        for item in listed_reports.get("items") or ():
            if isinstance(item, Mapping) and item.get("id") is not None:
                report_aps.append(program_handle(item["id"]))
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
                   "at": result_at if result_at is not None else now, "by": result_by,
                   "report_ap": result_report_ap, "no_report_reason": result_no_report_reason},
        "seal": cards._seal_request_columns(document.get("seal_request")),
        "report_aps": report_aps,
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
    seal = record["seal"]
    tx.execute(
        "INSERT INTO prog_cards(program, card_ap, kind, purpose_text, purpose_rev, purpose_why, purpose_at, "
        "purpose_by, progress_text, progress_at, progress_by, result_state, result_text, result_report_ap, "
        "result_no_report_reason, result_at, result_by, seal_request_why, seal_request_at, seal_request_by, "
        "updated_at, version) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1) "
        "ON CONFLICT(program) DO UPDATE SET card_ap = excluded.card_ap, kind = excluded.kind, "
        "purpose_text = excluded.purpose_text, purpose_rev = excluded.purpose_rev, "
        "purpose_why = excluded.purpose_why, purpose_at = excluded.purpose_at, purpose_by = excluded.purpose_by, "
        "progress_text = excluded.progress_text, progress_at = excluded.progress_at, "
        "progress_by = excluded.progress_by, result_state = excluded.result_state, "
        "result_text = excluded.result_text, result_report_ap = excluded.result_report_ap, "
        "result_no_report_reason = excluded.result_no_report_reason, "
        "result_at = excluded.result_at, result_by = excluded.result_by, "
        "seal_request_why = excluded.seal_request_why, seal_request_at = excluded.seal_request_at, "
        "seal_request_by = excluded.seal_request_by, "
        "updated_at = excluded.updated_at, version = prog_cards.version + 1",
        (program, record["card_ap"], record["kind"], purpose["text"], purpose["rev"], purpose["why"],
         purpose["at"], purpose["by"], progress["text"], progress["at"], progress["by"], result["state"],
         result["text"], result["report_ap"], result["no_report_reason"], result["at"], result["by"],
         seal["seal_request_why"], seal["seal_request_at"], seal["seal_request_by"], record["updated_at"]),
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


_EASTERN = ZoneInfo("America/New_York")
_STAMP = r"\d{4}-\d\d-\d\d \d\d:\d\d"
_REPORT_WRITING = re.compile(
    rf"\*\*HTML report\*\* · being written since (?P<since>{_STAMP})(?: · opened by (?P<opener>.+?))?"
    r" · trigger: (?P<trigger>[a-z_]+)")
_REPORT_LANDED = re.compile(
    rf"\*\*HTML report\*\* · landed (?P<landed>{_STAMP}) · written by (?P<writer>.+?)"
    rf" · trigger: (?P<trigger>[a-z_]+)(?: · updated (?P<updated>{_STAMP}))?"
    rf"(?: · being written since (?P<since>{_STAMP}))?")
_BRIEF_HEADING = re.compile(rf"## Brief(?: · (?P<stamp>{_STAMP})(?: · opened by (?P<opener>.+))?)?")
_REPORT_SECTION = re.compile(
    r"^## (?:Brief(?:[ \t].*)?|How this page is written and landed|Result)[ \t]*$", re.MULTILINE)


def _report_source(source: Any, *, live: bool) -> tuple[list[Mapping[str, Any]], Path | None]:
    """Read one explicit fixture or the local nodes cache, never a Workflowy HTTP endpoint."""
    if source is None:
        if not live:
            return [], None
        from ..meta.records import read_snapshot
        try:
            _, data = read_snapshot()
        except (OSError, ValueError, TypeError, KeyError) as error:
            raise ProgInvalidRecord(f"reports snapshot missing or unreadable: {error}") from None
    elif isinstance(source, (Path, str)):
        try:
            data = json.loads(Path(source).read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as error:
            raise ProgInvalidRecord(f"{source}: reports snapshot unreadable ({error})") from None
    else:
        data = source
    repo_dir = None
    if isinstance(data, Mapping):
        if data.get("repo_dir") is not None:
            try:
                repo_dir = Path(data["repo_dir"])
            except TypeError:
                raise ProgInvalidRecord("reports snapshot repo_dir must be a path") from None
        if "archive" in data:
            from nexus_adapter import NexusAdapterError, parse_archive_export
            try:
                data = parse_archive_export(data).nodes
            except NexusAdapterError as error:
                raise ProgInvalidRecord(f"reports snapshot invalid archive envelope: {error}") from None
        elif "snapshot_schema_version" in data:
            from nexus_adapter import NexusAdapterError, parse_snapshot_v1
            try:
                data = parse_snapshot_v1(data).nodes
            except NexusAdapterError as error:
                raise ProgInvalidRecord(f"reports snapshot invalid v1 envelope: {error}") from None
        elif "nodes" in data:
            data = data["nodes"]
        elif "name" in data or "nm" in data:
            data = [data]
        else:
            data = {key: value for key, value in data.items() if key != "repo_dir"}
    if isinstance(data, Mapping):
        data = list(data.values())
    if not isinstance(data, list) or any(not isinstance(node, Mapping) for node in data):
        raise ProgInvalidRecord("reports snapshot must contain a list or mapping of nodes")
    return data, repo_dir


def _report_stamp(value: str, field: str) -> float:
    """The door's exact minute-resolution Eastern wall clock as UTC epoch seconds."""
    try:
        return datetime.strptime(value, "%Y-%m-%d %H:%M").replace(tzinfo=_EASTERN).timestamp()
    except (ValueError, OverflowError):
        raise ProgInvalidRecord(f"{field}: invalid America/New_York report stamp {value!r}") from None


def _report_briefs(note: str, *, created_at: float, landed_at: float | None,
                   since: float | None, opener: str | None) -> list[dict[str, Any]]:
    """Parse recorded briefs and the trailing writer Result once, without inventing actors or clocks."""
    sections = list(_REPORT_SECTION.finditer(note))
    briefs = []
    writer_result = None
    for index_, section in enumerate(sections):
        heading = section.group().rstrip()
        end = sections[index_ + 1].start() if index_ + 1 < len(sections) else len(note)
        body = note[section.end():end].strip() or None
        if heading == "## Result":
            writer_result = body
        if not heading.startswith("## Brief"):
            continue
        match = _BRIEF_HEADING.fullmatch(heading)
        if match is None:
            raise ProgInvalidRecord(f"invalid report brief heading {heading!r}")
        seq = len(briefs) + 1
        if seq == 1:
            if match["stamp"] is not None:
                raise ProgInvalidRecord("the first report brief must use the bare ## Brief heading")
            opened_at = created_at if landed_at is not None else since
            opened_by = None if landed_at is not None else opener
        else:
            if match["stamp"] is None:
                raise ProgInvalidRecord(f"report brief {seq} is missing its recorded timestamp")
            opened_at = _report_stamp(match["stamp"], f"brief {seq}")
            opened_by = _text_or_none(match["opener"], f"brief {seq} opened_by")
        if opened_at is None:
            raise ProgInvalidRecord(f"report brief {seq} has no recorded opening time")
        briefs.append({"seq": seq, "opened_at": opened_at, "opened_by": opened_by, "words_since_at": None,
                       "brief_text": body, "writer_result_text": None})
    if briefs:
        briefs[-1]["writer_result_text"] = writer_result
    return briefs


def _report_record(node: Mapping[str, Any], *, repo_dir: Path | None) -> dict[str, Any]:
    """One active report head, disk artifact, links, and brief history as validated typed data."""
    import hashlib
    import oc_export
    import oc_export_layout as layout

    name = node.get("name") or node.get("nm") or ""
    core = layout.ap_of(name)
    handle = cards.anchor_point(f"[ap:{core}]" if core else None, "report_ap")
    title = re.sub(r"^.*?HTML report · ", "", layout.plain_title(name)).strip()
    title = cards._required_text(title, "report title")
    note = node.get("note") or node.get("no") or ""
    if not isinstance(note, str):
        raise ProgInvalidRecord(f"{handle}: report note must be text")
    lines = note.splitlines()
    first = lines[0] if lines else ""
    head = _REPORT_LANDED.fullmatch(first)
    landed_at = updated_at = since = opener = landed_by = None
    if head is not None:
        landed_at = _report_stamp(head["landed"], f"{handle} landed")
        landed_by = cards._required_text(head["writer"], "landed_by")
        if head["updated"] is not None:
            updated_at = _report_stamp(head["updated"], f"{handle} updated")
        if head["since"] is not None:
            since = _report_stamp(head["since"], f"{handle} being written since")
    else:
        head = _REPORT_WRITING.fullmatch(first)
        if head is None:
            raise ProgInvalidRecord(f"{handle}: malformed HTML report head")
        since = _report_stamp(head["since"], f"{handle} being written since")
        opener = _text_or_none(head["opener"], "opened_by")
    trigger = cards._choice(head["trigger"], "trigger_kind", reports.TRIGGER_KINDS)
    created = node.get("createdAt")
    if created is not None:
        if isinstance(created, bool) or not isinstance(created, int):
            raise ProgInvalidRecord(f"{handle}: snapshot createdAt must be integer epoch seconds")
        created_at = cards._optional_epoch(created, "createdAt")
    else:
        created_at = landed_at if landed_at is not None else since
    if created_at is None:
        raise ProgInvalidRecord(f"{handle}: no recorded report creation time")
    home_program = about_ref = None
    links = []
    for line in lines[1:]:
        if not line.strip():
            break
        key, separator, value = line.partition(" → ")
        if not separator:
            continue
        if key == "Home":
            home_program = cards.anchor_point(value.strip(), "home_program")
        elif key == "About":
            about_ref = _text_or_none(value, "about_ref")
        elif key in ("For the human", "Also on"):
            links.append({"target_ap": cards.anchor_point(value.strip(), key),
                          "link_kind": "human_page" if key == "For the human" else "also_program"})
        elif key == "File":
            _text_or_none(value, "File")
    artifact_path = html_sha256 = None
    if landed_at is not None:
        repository = repo_dir if repo_dir is not None else oc_export.default_repository()
        try:
            folder = oc_export.artifact_dir(repository, core)
            if folder is None or not (folder / "index.html").is_file():
                raise FileNotFoundError(f"no landed index.html for {handle}")
            artifact = folder / "index.html"
            artifact_path = artifact.resolve().relative_to(repository.resolve()).as_posix()
            html_sha256 = hashlib.sha256(artifact.read_bytes()).hexdigest()
        except (OSError, ValueError) as error:
            raise ProgInvalidRecord(f"{handle}: landed report artifact missing or unreadable ({error})") from None
    return {
        "report_ap": handle, "title": title, "home_program": home_program, "about_ref": about_ref,
        "trigger_kind": trigger, "state": "writing" if since is not None else "landed",
        "artifact_path": artifact_path, "html_sha256": html_sha256, "created_at": created_at,
        "landed_at": landed_at, "landed_by": landed_by, "updated_at": updated_at, "links": links,
        "briefs": _report_briefs(note, created_at=created_at, landed_at=landed_at, since=since, opener=opener),
    }


def _report_records(nodes: list[Mapping[str, Any]], *, repo_dir: Path | None,
                    card_records: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Select active exact-tag reports and cross-check card membership without fabricating missing reports."""
    import oc_export_layout as layout
    found = {}
    for node in nodes:
        if node.get("completed") or node.get("completedAt"):
            continue
        if not layout.has_tag(node.get("name") or node.get("nm"), "prog-html"):
            continue
        record = _report_record(node, repo_dir=repo_dir)
        if record["report_ap"] in found:
            raise ProgInvalidRecord(f"duplicate active report {record['report_ap']} in snapshot")
        found[record["report_ap"]] = record
    for card in card_records:
        for report_ap in card["report_aps"]:
            report = found.get(report_ap)
            if report is not None and card["program"] != report["home_program"]:
                report["links"].append({"target_ap": card["program"], "link_kind": "also_program"})
        report = found.get(card["result"]["report_ap"])
        if report is not None:
            report["links"].append({"target_ap": card["program"], "link_kind": "card_result"})
    return list(found.values())


def _write_report(tx: Any, record: Mapping[str, Any]) -> None:
    """Upsert one fully validated report and its normalized children in the importer's one transaction."""
    columns = ("report_ap", "title", "home_program", "about_ref", "trigger_kind", "state", "artifact_path",
               "html_sha256", "created_at", "landed_at", "landed_by", "updated_at")
    tx.execute(
        "INSERT INTO prog_reports(" + ", ".join(columns) + ", version) VALUES ("
        + ", ".join("?" for _ in columns) + ", 1) ON CONFLICT(report_ap) DO UPDATE SET "
        + ", ".join(f"{column} = excluded.{column}" for column in columns if column != "report_ap")
        + ", version = prog_reports.version + 1", tuple(record[column] for column in columns))
    for link in record["links"]:
        tx.execute("INSERT OR IGNORE INTO prog_report_links(report_ap, target_ap, link_kind) VALUES (?, ?, ?)",
                   (record["report_ap"], link["target_ap"], link["link_kind"]))
    for brief in record["briefs"]:
        tx.execute(
            "INSERT INTO prog_report_briefs(report_ap, seq, opened_at, opened_by, words_since_at, brief_text, "
            "writer_result_text) VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(report_ap, seq) DO UPDATE SET "
            "opened_at = excluded.opened_at, opened_by = excluded.opened_by, words_since_at = excluded.words_since_at, "
            "brief_text = excluded.brief_text, writer_result_text = excluded.writer_result_text",
            (record["report_ap"], brief["seq"], brief["opened_at"], brief["opened_by"], brief["words_since_at"],
             brief["brief_text"], brief["writer_result_text"]))
    tx.event("prog.report_changed", program=record["home_program"], subject=record["report_ap"],
             body={"source": "legacy_migrate", "report_ap": record["report_ap"], "state": record["state"]})


# @beacon[
#   id=engine-prog-cards-migrate@migrate,
#   slice_labels=opc-cards-reports,opc-engine,opc-program-core,opc-html-report,
#   kind=ast,
#   comment=Offline atomic cutover of card marks passive Seal requests and active report histories; default marks and snapshot fail closed, artifacts use the canonical locator, and Eastern stamps never invent creation or opener facts.,
# ]
def migrate(store: Store, *, cards_dir: Path | str | None = None, reports_source: Any = None,
            map_file: Path | str | None = None,
            apply: bool = False, verify: bool = False, now: float | None = None) -> dict[str, Any]:
    """Import cards and active reports atomically, or describe the offline import without writing.

    Directory and source admission precede SQLite writes. The schema admission preserves the legacy empty-table
    diagnostic on invalid Owed prose; all operational data is validated before the single ``"prog"`` transaction.
    Explicit card fixtures without report input remain isolated from all host snapshot and artifact paths.
    """
    folder = Path(cards_dir) if cards_dir is not None else default_cards_dir()
    documents = _documents(folder)
    report_nodes, repo_dir = _report_source(reports_source, live=cards_dir is None)
    overrides = _overrides(map_file)
    stamp_value = time.time() if now is None else cards._optional_epoch(now, "now")

    if apply:
        cards.ensure(store)
        reports.ensure(store)
        rows.ensure(store)

    records: list[dict[str, Any]] = []
    owners_of: dict[str, Path] = {}
    for source, document in documents:
        record = _card_record(document, source=source, now=stamp_value, overrides=overrides)
        if record["program"] in owners_of:
            raise ProgInvalidRecord(
                f"{source}: {record['program']} already has a card file at {owners_of[record['program']]}")
        owners_of[record["program"]] = source
        records.append(record)
    report_records = _report_records(report_nodes, repo_dir=repo_dir, card_records=records)

    stamp: str | None = None
    if apply:
        stamp = str(float(stamp_value))
        with store.write("prog") as tx:
            for record in records:
                _write_card(tx, record, stamp_value)
            for record in report_records:
                _write_report(tx, record)
            tx.execute("INSERT OR REPLACE INTO prog_cards_meta(key, value) VALUES (?, ?)",
                       (CardsStore.MIGRATED_KEY, stamp))

    migrated = CardsStore.is_migrated(store)
    summary: dict[str, Any] = {
        "applied": bool(apply),
        "cards": len(records),
        "owed": sum(len(record["owed"]) for record in records),
        "reports": len(report_records),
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
        summary["stored_reports"] = (
            int(store.read("SELECT COUNT(*) FROM prog_reports")[0][0]) if migrated else 0)
    return summary
