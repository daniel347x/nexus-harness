"""Cache-only Manager pages (L2) and named human-curated Docks (L6).

The CLI owns the ingest lock. Tests inject ``wf`` with the daemon's JSON call
interface; production uses oc_export.Source and never asks for a browser tab.
The paragraph and verification helpers are also used by the L3 cache reader.
"""
from __future__ import annotations

import asyncio
from collections import defaultdict
from datetime import datetime, timezone
import hashlib
import html
import json
from pathlib import Path
import re
import time

from memory import chunking, edges, quote, retention, store
from memory.labels import NY
from memory.search import date_bound
from oc_export import Source


DAEMON_SCRATCH = Path(
    "/mnt/e/__daniel347x/__Dan_Root/__repos/oc-scratch/opencode-companion/memory-daemon")
ARCHIVE_FOLDER = Path("/mnt/e/__daniel347x/__Files/ManagerLibrary/workflowy")
AP = re.compile(r"\[ap:([A-Z0-9]{4,8})\]")
TRAILING_TAGS = re.compile(r"(?:\s+#[\w:/-]+)+\s*$")
RELAY = re.compile(r"^\s*(?:\*\*)?Dan (?:rules|writes):(?:\*\*)?\s*", re.I)
DOUBLE_QUOTE = re.compile(r'“([^”]+)”|"([^"]+)"')
BLOCK_QUOTE = re.compile(r"(?m)^(?:[ \t]*>.*(?:\n|$))+")


def _ap_core(value: str | None) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    match = AP.search(text)
    if match:
        return match.group(1)
    if re.fullmatch(r"[A-Z0-9]{4,8}", text):
        return text
    return None


def _check_room(answer, label: str) -> dict:
    if not isinstance(answer, dict) or answer.get("ok") is False or answer.get("error"):
        err = answer.get("error") if isinstance(answer, dict) else answer
        raise RuntimeError(f"room_{label}_failed: {err}")
    return answer


def room_program_roots(room) -> tuple[frozenset[str], frozenset[str]]:
    """Collect all Room program root AP cores and optional UUIDs via Room.programs(include_sealed=True)."""
    cores: set[str] = set()
    uuids: set[str] = set()
    cursor = None
    while True:
        page = _check_room(
            room.programs(include_sealed=True, limit=100, cursor=cursor, live=False),
            "programs",
        )
        for item in page.get("items") or ():
            if not isinstance(item, dict):
                continue
            for field in ("id", "root_ap", "handle", "ap"):
                core = _ap_core(item.get(field))
                if core:
                    cores.add(core)
            for field in ("root_uuid", "uuid", "node_uuid"):
                val = item.get(field)
                if isinstance(val, str) and val.strip():
                    uuids.add(val.strip())
        if not page.get("has_more"):
            break
        nxt = page.get("next_cursor")
        if not nxt or nxt == cursor:
            raise RuntimeError("room_programs_cursor_stalled")
        cursor = nxt
    return frozenset(cores), frozenset(uuids)


def is_room_program(row: dict, program_cores: frozenset[str], program_uuids: frozenset[str]) -> bool:
    """True iff row matches a Room program root by exact UUID or canonical AP core (zero tag inspection)."""
    if not program_cores and not program_uuids:
        return False
    rid = row.get("id")
    if isinstance(rid, str) and rid in program_uuids:
        return True
    _, core, _ = identity(row.get("name"))
    return bool(core and core in program_cores)


def plain(text) -> str:
    """Workflowy name markup is presentation, not part of a tag or AP handle."""
    return html.unescape(re.sub(r"</?(?:b|i|u|s|span|a)(?:\s[^>]*)?>", "", str(text or "")))


def identity(name) -> tuple[str, str | None, list[str]]:
    name = plain(name).strip()
    found = AP.match(name)
    core = found.group(1) if found else None
    title = name[found.end():].strip() if found else name
    trailing = TRAILING_TAGS.search(title)
    tags = trailing.group().split() if trailing else []
    return TRAILING_TAGS.sub("", title).strip(), core, tags


def timestamp(value) -> int:
    """Raw Workflowy numbers are seconds; front matter times are ISO strings."""
    if value is None or value == "":
        return 0
    if isinstance(value, str) and not re.fullmatch(r"-?\d+(?:\.\d+)?", value):
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return int(moment.timestamp() * 1000)
    number = float(value)
    return int(number if abs(number) >= 100_000_000_000 else number * 1000)


def record_time(row, name="modified") -> int:
    for key in (name + "At", name, name + "_at"):
        if row.get(key) is not None:
            return timestamp(row[key])
    return 0


def outline(records, root_id, *, include_programs=False,
            program_cores: frozenset[str] = frozenset(),
            program_uuids: frozenset[str] = frozenset()):
    """Walk raw records in outline order, excluding Room program subtrees by AP core / UUID."""
    by_id = {row["id"]: row for row in records}
    children = defaultdict(list)
    for row in records:
        children[row.get("parent_id")].append(row["id"])
    for siblings in children.values():
        if any("priority" in by_id[node_id] for node_id in siblings):
            siblings.sort(key=lambda node_id: (by_id[node_id].get("priority", 0), node_id))
    stack = [(root_id, 1)]
    while stack:
        node_id, depth = stack.pop()
        row = by_id[node_id]
        if not include_programs and is_room_program(row, program_cores, program_uuids):
            continue
        yield row, depth
        stack.extend((child, depth + 1) for child in reversed(children[node_id]))


# @beacon[
#   id=opc-memory@l2_render_page,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Renders a raw cached page in outline order with completed descendants retained and Room program subtrees excluded by canonical AP core or UUID; keeps its AP handle tags and full source-subtree dates.,
# ]
def render_page(records, root_id, *,
                program_cores: frozenset[str] = frozenset(),
                program_uuids: frozenset[str] = frozenset()) -> tuple[str, str, dict]:
    """Return the title, Markdown and source metadata for one cached page."""
    rows = list(outline(records, root_id, program_cores=program_cores, program_uuids=program_uuids))
    if not rows:
        return "", "", {}
    root = rows[0][0]
    title, ap, tags = identity(root.get("name"))
    parts = []
    for row, depth in rows:
        heading = title if depth == 1 else plain(row.get("name")).strip()
        if depth > 1 and row.get("completed"):
            heading += " (completed)"
        parts.append("#" * min(depth, 6) + " " + heading)
        if row.get("note"):
            parts.append(str(row["note"]))
    meta = {"ap": ap, "tags": tags, "original_name": root.get("name", ""),
            "created_ts": record_time(root, "created"),
            "modified_ts": max(record_time(row) for row, _ in
                               outline(records, root_id, include_programs=True))}
    return title, "\n\n".join(parts), meta


def paragraph_class(text) -> str:
    return "relayed" if RELAY.match(text) else "program"


def quotation_spans(text):
    """Yield tested spans with their source offsets, before long chunk cuts."""
    spans = []
    for match in DOUBLE_QUOTE.finditer(text):
        body = match.group(1) if match.group(1) is not None else match.group(2)
        if len(body) >= 20:
            spans.append((match.start(), body))
    for match in BLOCK_QUOTE.finditer(text):
        spans.append((match.start(), "\n".join(
            re.sub(r"^[ \t]*>\s?", "", line) for line in match.group().splitlines())))
    for match in re.finditer(r"(?m)^[ \t]*(?:\*\*)?Dan (?:rules|writes):[^\n]*(?:\n(?![ \t]*\n)[^\n]*)*", text):
        body = RELAY.sub("", match.group())
        body = re.split(r"\(relayed by\b", body, maxsplit=1, flags=re.I)[0].strip()
        if body:
            spans.append((match.start(), body))
    return sorted(spans, key=lambda item: item[0])


# @beacon[
#   id=opc-memory@verified_page,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Cuts Desk stamps before chunking and verifies whole quoted spans against level one; releases source and quotation staging before streaming fingerprints. Edges originate at the source chunk and the content fingerprint includes the verification outcome.,
# ]
def verified_page(db, doc, text, context, *, default_class="program", classify=None):
    """Build labelled chunks and evidence, then release verification staging before fingerprinting."""
    doc = dict(doc)
    key, level = doc["key"], doc["level"]
    clean, linked = edges.cut_stamps(text, key, level)
    if doc.get("title"):
        doc["title"], stamped_title = edges.cut_stamps(doc["title"], key, level)
        linked.extend(stamped_title)
    context, _ = edges.cut_stamps(context, key, level)
    paragraphs = chunking.paragraphs(clean, classify=classify, default_class=default_class)
    chunks = [{"seq": 0, "text": context, "class": "context", "retrievable": 0}]
    ranges, cursor = [], 0
    for seq, chunk in enumerate(paragraphs, 1):
        chunk["seq"] = seq
        start = clean.find(chunk["text"], cursor)
        # Chunking only strips edges, merges adjacent blocks and cuts sentences.
        # The source position is retained even when a heading separates blocks.
        if start < 0:
            start = cursor
        cursor = start + len(chunk["text"])
        ranges.append((start, cursor, chunk))
        chunks.append(chunk)
        linked += edges.mentions(chunk["text"], f"{key}¶{seq}", level, doc["event_ts"])
    spans = quotation_spans(clean)
    verified = 0
    for pos, span in spans:
        result = quote.find(db, span, session=doc.get("session"))
        if not result.found:
            continue
        verified += 1
        if not ranges:
            continue
        containing = next((chunk for start, end, chunk in ranges if start <= pos < end), None)
        if containing is None:
            containing = next((chunk for start, _, chunk in ranges if start >= pos), ranges[-1][2])
        linked.append({"src": f"{key}¶{containing['seq']}",
                       "rel": "relays" if containing["class"] == "relayed" else "quotes",
                       "dst": result.ref, "src_level": level, "dst_level": 1,
                       "how": "verified", "ts": result.turn_ts,
                       "meta_json": {"quote": span, "session": result.session}})
    meta = dict(doc.get("meta_json") or {})
    meta["quotes"] = {"spans": len(spans), "verified": verified}
    doc["meta_json"] = meta
    del text, clean, paragraphs, ranges, spans
    return finish_doc(doc, chunks, linked)


def finish_doc(doc, chunks, linked):
    """Stream byte-identical JSON and joined-page fingerprints without whole-document copies."""
    doc = dict(doc)
    content = hashlib.sha256()
    encoder = json.JSONEncoder(ensure_ascii=False, sort_keys=True)
    for part in encoder.iterencode({"doc": doc, "chunks": chunks, "edges": linked}):
        content.update(part.encode("utf-8"))
    doc["content_sha"] = content.hexdigest()
    page = hashlib.sha256()
    for index, chunk in enumerate(chunks):
        if index:
            page.update(b"\n\n")
        page.update(chunk["text"].encode("utf-8"))
    doc["page_sha"] = page.hexdigest()
    return doc, chunks, linked


def write_doc(db, built) -> bool:
    doc, chunks, linked = built
    changed = db.upsert_doc(doc, chunks, linked)
    if changed:
        edges.copy_of(db, doc["key"])
    return changed


# @beacon[
#   id=opc-memory@page_document,
#   slice_labels=opc-memory-time,
#   kind=ast,
#   comment=Builds current L2 or L6 page text dated by root creation with subtree modification stored separately; verifies quotes without treating creation as a text-version date.,
# ]
def page_document(db, records, root_id, *, level=2, session=None, kind=None,
                  dock_name=None, extra_meta=None, parent_key=None,
                  program_cores: frozenset[str] = frozenset(),
                  program_uuids: frozenset[str] = frozenset()):
    title, text, meta = render_page(records, root_id, program_cores=program_cores,
                                    program_uuids=program_uuids)
    if not meta:
        return None
    meta.update(extra_meta or {})
    key = "wf:" + root_id
    date = datetime.fromtimestamp(meta["created_ts"] / 1000, NY).strftime("%Y-%m-%d")
    ap = f"[ap:{meta['ap']}]" if meta["ap"] else root_id
    context = (f"Dan's Dock {dock_name} · {title}" if level == 6 else
               f"{session} · Anchor Point {ap} · {date} · {title}")
    doc = {"key": key, "level": level, "author": "human-curated" if level == 6 else "manager",
           "kind": "dock-page" if level == 6 else kind or (
               "forklift" if title.startswith("🚜 Forklift") else "anchor-point"),
           "title": title, "session": session, "ap": meta["ap"],
           "event_ts": meta["created_ts"], "modified_ts": meta["modified_ts"], "meta_json": meta}
    built = verified_page(db, doc, text, context,
                          default_class="curated" if level == 6 else "manager")
    if parent_key:
        built[2].append({"src": key, "rel": "child_of", "dst": parent_key,
                         "src_level": level, "dst_level": level, "how": "mechanical"})
        built = finish_doc({k: v for k, v in built[0].items()
                            if k not in ("content_sha", "page_sha")}, built[1], built[2])
    return built


class Snapshot:
    """A complete flat cache export, indexed once for direct-child inventories."""

    def __init__(self, records):
        self.records = records
        self.by_id = {row["id"]: row for row in records}
        self.children = defaultdict(list)
        for row in records:
            self.children[row.get("parent_id")].append(row)
        for siblings in self.children.values():
            if any("priority" in row for row in siblings):
                siblings.sort(key=lambda row: (row.get("priority", 0), row["id"]))
        self.root = next(row for row in records if row.get("parent_id") not in self.by_id)

    def subtree(self, root_id):
        stack = [self.by_id[root_id]]
        while stack:
            row = stack.pop()
            yield row
            stack.extend(reversed(self.children[row["id"]]))

    def modified(self, root_id):
        return max((record_time(row) for row in self.subtree(root_id)), default=0)


class _PayloadReader:
    """Measure raw replies without serializing the decoded export again."""

    def __init__(self, wf):
        self.wf = wf
        self.last_bytes = 0

    async def call(self, family, verb, params):
        text = await self.wf.call(family, verb, params)
        # Bound the temporary UTF-8 allocation even for a large selected dock.
        if isinstance(text, str):
            self.last_bytes = sum(len(text[start:start + 65536].encode("utf-8"))
                                  for start in range(0, len(text), 65536))
        else:
            self.last_bytes = len(text) if isinstance(text, (bytes, bytearray)) else 0
        return text


# @beacon[
#   id=opc-memory@MemorySource,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Uses the shared export reader and error handling with raw UTF-8 byte counts instead of a JSON serialization copy; discovers all direct children through the general cache-only node.children seam.,
# ]
class MemorySource(Source):
    """Shared cache reader, measured without a second JSON serialization."""

    def __init__(self, wf):
        super().__init__(_PayloadReader(wf), DAEMON_SCRATCH)
        self.bytes_read = 0

    async def _json(self, family, verb, params):
        data = await super()._json(family, verb, params)
        self.bytes_read += data.get("bytes_written") or self.wf.last_bytes
        return data

    async def children(self, handle):
        """Complete direct-child metadata, including completed rows and createdAt."""
        from oc_export import ExportFailed
        try:
            return await self._json("node", "children", {"root_handle": handle})
        except ExportFailed as error:
            if error.code == "root_not_in_cache":
                return None
            raise


async def snapshot(source, handle):
    """Read one selected dock's complete cache export, including completed rows."""
    from oc_export import EmptyExport, ExportFailed
    try:
        return Snapshot(await source.records(handle))
    except EmptyExport:
        return None
    except ExportFailed as error:
        if error.code == "root_not_in_cache":
            return None
        raise


def unchanged(db, row, *, full=False):
    if full:
        return False
    previous = db.execute("SELECT modified_ts FROM docs WHERE key=?", ("wf:" + row["id"],)).fetchone()
    modified = record_time(row)
    return bool(previous and modified and modified <= (previous["modified_ts"] or 0))


def _seat_dock_entries(room, *, full: bool = False, since: int | None = None) -> list[dict]:
    """Select Manager Session Docks strictly via Room.seat('role:primary') and Room.seat_by_number."""
    seat_ans = _check_room(room.seat("role:primary"), "seat_primary")
    data = seat_ans.get("data") or {}
    newest = int(data.get("seat_number") or 0)
    if newest <= 0:
        return []
    start_num = 1 if (full or since is not None) else max(1, newest - 2)
    docks: list[dict] = []
    for number in range(start_num, newest + 1):
        ans = room.seat_by_number("role:primary", number)
        if not isinstance(ans, dict):
            raise RuntimeError(f"room_seat_by_number_failed: non-dict answer for {number}")
        if ans.get("ok") is False or ans.get("error"):
            err = ans.get("error")
            code = err.get("code") if isinstance(err, dict) else err
            if code == "not_found":
                continue
            raise RuntimeError(f"room_seat_by_number_failed: {err}")
        row = ans.get("data") or {}
        if not isinstance(row, dict):
            continue
        handle = row.get("dock_handle") or row.get("dock_id") or row.get("root_id") or row.get("socket")
        if not handle:
            continue
        docks.append({
            "handle": str(handle),
            "core": _ap_core(str(handle)),
            "session": str(row.get("label") or f"Manager-Session-{number:03d}"),
            "seat_number": number,
            "created_at": row.get("created_at") or row.get("started_at"),
        })
    return docks


async def _ingest(args, cfg, wf, archive_paths=None, *, room=None):
    source = MemorySource(wf)
    db, level = args.store, 6 if 6 in args.levels else 2
    counts = {"documents": 0, "pages": 0, "unchanged": 0, "docks": 0, "deleted": 0,
              "missing_roots": 0, "programs_skipped": 0,
              "archive_files": 0, "archive_bytes": 0, "archive_files_unchanged": 0}
    full = bool(getattr(args, "full", False))
    now = int(getattr(args, "now_ms", None) or time.time() * 1000)
    owned_room = None
    if room is None:
        from engine.room import Room
        room = owned_room = Room.open(cfg.get("engine_store_path") if isinstance(cfg, dict) else None)
    try:
        program_cores, program_uuids = room_program_roots(room)
        live_ids: set[str] = set()
        seat_entries: list[dict] = []
        if level == 6:
            docks = [{"id": handle, "session": None} for handle in
                     (getattr(args, "l6_dock", None) or cfg.get("l6_docks", []))]
        else:
            since = date_bound(getattr(args, "since", None), now)
            seat_entries = _seat_dock_entries(room, full=full, since=since)
            docks = []
            for entry in seat_entries:
                if since is not None and not full:
                    created = timestamp(entry.get("created_at"))
                    if created and created < since:
                        continue
                docks.append({"id": entry["handle"], "session": entry["session"]})

        async def scan(dock, terrain, session=None, sub_session=False, archive=None):
            counts["docks"] += 1
            dock_title = plain(dock.get("name", ""))
            for row in terrain.children[dock["id"]]:
                if archive is not None and row["id"] in live_ids:
                    continue
                if is_room_program(row, program_cores, program_uuids):
                    counts["programs_skipped"] += 1
                    key = "wf:" + row["id"]
                    old = db.execute("SELECT level FROM docs WHERE key=?", (key,)).fetchone()
                    if old and old["level"] == level:
                        store.delete_doc(db, key)
                        counts["deleted"] += 1
                    continue
                counts["pages"] += 1
                modified = terrain.modified(row["id"])
                if retention.is_expired(level, record_time(row, "created"), modified, now, cfg, admission=True):
                    counts["expired_skipped"] = counts.get("expired_skipped", 0) + 1
                    continue
                if unchanged(db, {**row, "modifiedAt": modified}, full=full):
                    counts["unchanged"] += 1
                    continue
                records = list(terrain.subtree(row["id"]))
                built = page_document(
                    db, records, row["id"], level=level, session=session,
                    kind="sub-session" if sub_session else None, dock_name=dock_title,
                    extra_meta={"archive": str(archive)} if archive is not None else None,
                    program_cores=program_cores, program_uuids=program_uuids,
                )
                if built and write_doc(db, built):
                    counts["documents"] += 1
                else:
                    counts["unchanged"] += 1

        for dock in docks:
            current = await snapshot(source, dock["id"])
            if current is None:
                counts["missing_roots"] += 1
                continue
            if level == 2:
                live_ids.update(current.by_id)
            root_row = current.root
            await scan(root_row, current, dock.get("session") if level == 2 else None, False)
            del current
        if level == 2 and getattr(args, "archives", False):
            all_seats = _seat_dock_entries(room, full=True)
            by_handle = {e["handle"]: e["session"] for e in all_seats}
            by_core = {e["core"]: e["session"] for e in all_seats if e.get("core")}
            paths = archive_paths if archive_paths is not None else sorted(
                ARCHIVE_FOLDER.glob("manager-sessions-*.json"))
            for path in map(Path, paths):
                raw = path.read_bytes()
                signature = hashlib.sha256(raw).hexdigest()
                marked = store.get_source_watermark(db, "l2_archive", str(path))
                if not full and marked is not None and marked.get("signature") == signature:
                    counts["archive_files_unchanged"] += 1
                    continue
                archived = Snapshot(json.loads(raw)["nodes"])
                counts["archive_files"] += 1
                counts["archive_bytes"] += len(raw)
                for row in archived.records:
                    _, core, _ = identity(row.get("name"))
                    sess_name = by_handle.get(row.get("id")) or (by_core.get(core) if core else None)
                    if sess_name:
                        await scan(row, archived, sess_name, archive=path)
                store.set_source_watermark(db, "l2_archive", str(path), signature=signature)
        if level == 2:
            store.set_watermark(db, "l2_sessions", scan_ts=now)
        counts.update(source_bytes=source.bytes_read, daemon_calls=source.calls,
                      daemon_seconds=round(source.seconds, 3))
        db.commit()
        return counts
    finally:
        if owned_room is not None:
            owned_room.store.close()


# @beacon[
#   id=opc-memory@l2_ingest,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Selects Manager session docks strictly through Room.seat('role:primary') and Room.seat_by_number, excludes Room program roots by canonical AP core or UUID (zero tag or title regexes), and watermarks immutable archive files by SHA-256 content digest.,
# ]
def ingest(args, cfg, *, wf=None, archive_paths=None, room=None):
    """Ingest selected cache docks via Room seat/program facts without title regexes or mtime."""
    async def run():
        if wf is not None:
            return await _ingest(args, cfg, wf, archive_paths, room=room)
        from oc_common import WorkflowyHTTP
        async with WorkflowyHTTP() as connection:
            return await _ingest(args, cfg, connection, archive_paths, room=room)
    return asyncio.run(run())
