"""Read-only App note sources, exact authorship admission and owned note edges.

Coverage is independent of History and stars: retained notes, saved views,
Recent roots and session notes are read on every ingest. Only a changed note
hash needs classification. No App store or History record is ever written.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import json
from pathlib import Path
import re
import time

from memory import chunking, edges, l1_history, note_parts, note_verification, refs, retention, store
from memory.l2_sessions import finish_doc, verified_page


@dataclass
class Note:
    source: str
    text: str
    entry: dict
    path: str
    target: str | None
    session: str | None = None
    root_handle: str | None = None

    @property
    def sha(self):
        return store.digest(self.text)

    @property
    def key(self):
        return refs.note_ref(self.source, "dan")

    @property
    def date(self):
        value = self.entry.get("noted")
        return int(value * 1000) if type(value) in (int, float) and value > 0 else 0


def read_json(path):
    """A missing unused store is empty; a damaged store is never a deletion."""
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(value, dict):
        raise ValueError(f"the App note store is not an object: {path}")
    return value


def root_handle(entry):
    rows = entry.get("entries") or []
    root = rows[0] if rows else {}
    selection = root.get("selection") or {}
    value = selection.get("value")
    if isinstance(value, dict):
        for kind in ("node", "subtree", "dock"):
            if isinstance(value.get(kind), str):
                return value[kind]
    return root.get("handle")


# @beacon[
#   id=opc-memory@app_notes.read_sources,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Reads all nonempty App notes from the settings-derived active and retained item stores saved views Recent roots and sessions without changing their files or inventing dates from stars.,
# ]
def read_sources(settings=None) -> list[Note]:
    if settings is None:
        from oc_history_settings import load
        settings = load()
    result = []
    path = Path(settings.item_favorites_dir) / "index.json"
    data = read_json(path)
    # An active entry wins if a damaged/legacy document repeats a retained key.
    entries = {**data.get("retained", {}), **data.get("stars", {})}
    for key, entry in entries.items():
        if not isinstance(entry, dict) or not isinstance(entry.get("note"), str) or not entry["note"].strip():
            continue
        identity = refs.item_target(key)
        target = identity["ref"]
        label = entry.get("label") if isinstance(entry.get("label"), dict) else {}
        session = label.get("title") or identity["history_key"]
        result.append(Note(key, entry["note"], entry, str(path), target, session))
    path = Path(settings.mark_path("view_saved"))
    for key, entry in read_json(path).get("entries", {}).items():
        if isinstance(entry, dict) and isinstance(entry.get("note"), str) and entry["note"].strip():
            source = key if key.startswith("view:") else "view:" + key
            result.append(Note(source, entry["note"], entry, str(path), None,
                               root_handle=root_handle(entry)))
    path = Path(settings.mark_path("view_roots"))
    roots = read_json(path).get("roots", [])
    roots = roots.values() if isinstance(roots, dict) else roots
    for entry in roots:
        if isinstance(entry, dict) and isinstance(entry.get("note"), str) and entry["note"].strip():
            # Saved and Recent copies are independent notes even at the same root.
            source = "view:recent:" + entry["key"]
            result.append(Note(source, entry["note"], entry, str(path), None,
                               root_handle=root_handle(entry)))
    path = Path(settings.mark_path("session_notes"))
    for key, entry in read_json(path).get("notes", {}).items():
        if isinstance(entry, dict) and isinstance(entry.get("note"), str) and entry["note"].strip():
            source = key if key.startswith("session:") else "session:" + key
            result.append(Note(source, entry["note"], entry, str(path), source,
                               source.removeprefix("session:")))
    return result


def view_target(db, handle) -> str | None:
    """Use the already indexed node identity; no tab, live fetch or guessed UUID."""
    if not isinstance(handle, str):
        return None
    ap = re.fullmatch(r"\[ap:([A-Z0-9]+)\]", handle, re.I)
    if ap:
        row = db.execute("SELECT key FROM docs WHERE ap IN (?,?) ORDER BY level,key LIMIT 1",
                         (ap[1].upper(), "[ap:" + ap[1].upper() + "]")).fetchone()
    elif re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f-]{27})?", handle, re.I):
        row = db.execute("SELECT key FROM docs WHERE substr(key,1,?)=? ORDER BY key LIMIT 1",
                         (len("wf:" + handle), "wf:" + handle)).fetchone()
        if not row and len(handle) == 36:
            return "wf:" + handle
    else:
        return None
    return row[0] if row else None


def resolve_roots(db, notes, *, resolver=None):
    """Resolve each new View handle once through the existing cache-only reader."""
    handles = set(note.root_handle for note in notes if note.root_handle)
    resolved, pending = {}, []
    for handle in handles:
        cached = store.get_meta(db, "app_note_root:" + handle)
        if cached:
            resolved[handle] = cached
        else:
            pending.append(handle)
    if pending:
        async def run():
            if resolver:
                return {handle: await resolver(handle) for handle in pending}
            from oc_common import WorkflowyHTTP
            from oc_seal_status import read_root
            async with WorkflowyHTTP() as connection:
                return {handle: await read_root(connection, handle) for handle in pending}

        try:
            roots = asyncio.run(run())
        except Exception:
            roots = {}
        for handle, root in roots.items():
            if isinstance(root, dict) and not root.get("error") and root.get("id"):
                resolved[handle] = "wf:" + root["id"]
                store.set_meta(db, "app_note_root:" + handle, resolved[handle])
    for note in notes:
        if note.root_handle:
            note.target = resolved.get(note.root_handle) or view_target(db, note.root_handle)


def context_for(note):
    date = time.strftime("%Y-%m-%d", time.gmtime(note.date / 1000)) if note.date else "date unknown"
    return f"App note · {note.source} · {date}"


def content_spans(spans, part):
    """Drop only fixed writer scaffolding, keeping each remaining exact range."""
    result = []
    for span in spans:
        if (span["kind"] == "dan") != (part == "dan"):
            continue
        if part == "dan":
            if span["text"].strip():
                result.append(span)
            continue
        cursor, start, body = span["start"], span["start"], []
        def flush():
            if body:
                text = "".join(body)
                if text.strip():
                    result.append({"kind": span["kind"], "start": start, "end": start + len(text), "text": text})
                body.clear()
        for line in span["text"].splitlines(keepends=True):
            if (line.rstrip("\r\n") in note_parts.LABELS or line.strip() == "---"
                    or note_parts.ENVELOPE.fullmatch(line)):
                flush()
                start = cursor + len(line)
            else:
                body.append(line)
            cursor += len(line)
        flush()
    return result


# @beacon[
#   id=opc-memory@app_notes.documents,
#   slice_labels=opc-memory,opc-memory-time,
#   kind=ast,
#   comment=Builds confirmed L1 note words and L3 agent summaries from exact current spans at the noted date; legacy undated notes remain explicitly date unknown with source annotation edges.,
# ]
def documents(db, note, partition):
    """Only independently confirmed own spans reach the existing L1 paragraph classifier."""
    verified = note_verification.admitted(note.text, partition)
    common = {"source": "app-note", "source_key": note.source, "note_sha": note.sha,
              "store_path": note.path,
              "root_key": (note.source.removeprefix("view:recent:") if note.source.startswith("view:recent:")
                           else note.source.removeprefix("view:") if note.source.startswith("view:") else None),
               "partition_version": note_parts.VERSION, "classification": partition["method"],
               "verification": partition.get("verification"),
              "flagged": partition["flagged"], "date_unknown": not bool(note.date),
              "noted": note.entry.get("noted"), "target": note.target,
              "root_handle": note.root_handle,
              "spans": [{k: v for k, v in span.items() if k != "text"} for span in verified]}
    if partition.get("failure"):
        common["classification_failure"] = partition["failure"]
    if note.target and note.target.startswith("h:"):
        common["history_key"], common["message_id"] = refs.history_parts(note.target)
    groups = {part: content_spans(verified, part) for part in ("dan", "summary")}
    keys = {part: refs.note_ref(note.source, part) for part in groups}
    for part in ("dan", "summary"):
        spans = groups[part]
        if not spans:
            continue
        level = 1 if part == "dan" else 3
        doc = {"key": keys[part], "level": level, "author": "dan" if part == "dan" else "program-agent",
               "kind": "note" if part == "dan" else "note-summary", "event_ts": note.date,
               "modified_ts": note.date, "session": note.session, "path": note.path,
               "title": "Note on " + note.source, "meta_json": dict(common)}
        # Keep disjoint Dan spans separate so a short paragraph cannot merge
        # across an intervening agent part, or manufacture a contiguous quote.
        if part == "dan":
            chunks = [{"seq": 0, "text": context_for(note), "class": "context", "retrievable": 0}]
            linked = []
            for span in spans:
                clean, stamp_edges = edges.cut_stamps(span["text"], doc["key"], 1)
                linked.extend(stamp_edges)
                own = chunking.paragraphs(clean, classify=l1_history.paragraph_class, default_class="said")
                for chunk in own:
                    chunk["seq"] = len(chunks)
                    ref = f"{doc['key']}¶{chunk['seq']}"
                    linked += edges.mentions(chunk["text"], ref, 1, note.date)
                    linked += edges.fate_edges(chunk["text"], ref, 1, note.date)
                    chunks.append(chunk)
        else:
            # Existing L3 quotation verification may climb a real quotation;
            # the surrounding summary remains agent-authored L3.
            doc, chunks, linked = verified_page(db, doc, "\n\n".join(s["text"] for s in spans),
                                                context_for(note))
            doc.pop("content_sha", None)
            doc.pop("page_sha", None)
        if note.target:
            linked.append({"src": doc["key"], "rel": "annotates" if part == "dan" else "summarizes",
                           "dst": note.target, "src_level": level, "how": "mechanical",
                           "ts": note.date, "meta": {"item_key": note.source}})
        if part == "dan" and groups["summary"]:
            linked.append({"src": doc["key"], "rel": "note_summary", "dst": keys["summary"],
                           "src_level": 1, "dst_level": 3, "how": "mechanical", "ts": note.date})
        yield finish_doc(doc, chunks, linked)


def coverage_key(source):
    return "app_note:" + store.digest(source)


def source_excerpt(db, note):
    """The App's anchored excerpt, or the indexed source when that excerpt is absent."""
    excerpt = note.entry.get("excerpt")
    if isinstance(excerpt, str) and excerpt.strip():
        return excerpt
    return db.doc_text(note.target)[:6000] if note.target else ""


def inventory(db):
    """Count all indexed note documents and substantive own-word source spans."""
    rows = db.execute("SELECT level,meta_json FROM docs WHERE substr(key,1,9)='app-note:'").fetchall()
    return {"l1_docs": sum(row["level"] == 1 for row in rows),
            "l1_spans": sum(sum(s["kind"] == "dan" for s in json.loads(row["meta_json"]).get("spans", []))
                            for row in rows if row["level"] == 1),
            "l3_docs": sum(row["level"] == 3 for row in rows)}


# @beacon[
#   id=opc-memory@app_notes.ingest,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Ingests App notes with exact typing and an independent authorship check; keeps all L1 spans and undated L3 summaries while skipping dated L3 summaries past L3's retention window; strictly migrates L1 quotation edges before summaries and reports before and after counts decisions and revoked edges without writing App stores.,
# ]
def ingest(args, cfg, *, notes=None, classifier=None, verifier=None, resolver=None) -> dict:
    """The CLI's ingest lock covers typing, independent verification and index writes."""
    from memory.l1_migration import remove_doc, replace_doc
    db = args.store
    now = int(getattr(args, "now_ms", None) or time.time() * 1000)
    notes = read_sources() if notes is None else notes
    resolve_roots(db, notes, resolver=resolver)
    counts = {"notes": len(notes), "unchanged": 0, "classified": 0, "labelled": 0,
               "changed": 0, "l1_spans": 0, "l3_parts": 0, "flagged": [],
               "before": inventory(db), "verified": 0, "verification_attempted": 0,
               "spans_to_l1": 0, "spans_to_l3": 0,
               "migration": {"remapped": 0, "reverified": 0, "invalidated": 0,
                             "copies_rebuilt": 0, "pending": [], "revoked": []},
              "levels_changed": [],
              "unknown_dates": sum(not note.date for note in notes), "unresolved_targets": []}
    pending, partitions, coverage = [], {}, {}
    def migrated(result):
        for field, value in result.items():
            if isinstance(value, list):
                counts["migration"].setdefault(field, []).extend(value)
            else:
                counts["migration"][field] = counts["migration"].get(field, 0) + value
    for note in notes:
        if not note.target:
            counts["unresolved_targets"].append(note.source)
        previous = store.get_meta(db, coverage_key(note.source))
        previous = json.loads(previous) if previous else {}
        fingerprint = store.digest(store.json_text({"sha": note.sha, "date": note.date, "target": note.target,
                                                    "session": note.session, "path": note.path}))
        coverage[note.source] = fingerprint
        old_partition = previous.get("partition") or {}
        old_check = old_partition.get("verification") or {}
        checked = old_check.get("version") == note_verification.VERSION and not old_check.get("failure")
        try:
            needs_check = bool(previous.get("sha") == note.sha and old_partition and not checked
                               and note_verification.candidates(note.text, old_partition))
        except (note_parts.PartitionError, KeyError, TypeError):
            old_partition = {}
            previous = {}
            needs_check = True
        if (not getattr(args, "full", False) and previous.get("version") == note_parts.VERSION
                and previous.get("fingerprint") == fingerprint and not needs_check):
            counts["unchanged"] += 1
            if previous.get("flagged"):
                counts["flagged"].append({"source": note.source, "why": previous.get("failure")})
            if (old_partition.get("verification") or {}).get("failure"):
                counts["flagged"].append({"source": note.source,
                    "why": old_partition["verification"]["failure"], "stage": "verification"})
            continue
        # A note's timing or resolved target may change without changing text.
        if (previous.get("version") == note_parts.VERSION
                and previous.get("sha") == note.sha and previous.get("partition")):
            try:
                spans = note_parts.verify(note.text, previous["partition"]["spans"])
            except note_parts.PartitionError:
                spans = None
            if spans:
                partitions[note.source] = {**previous["partition"], "spans": spans}
                continue
        spans = note_parts.labelled(note.text)
        if spans:
            partitions[note.source] = {"spans": spans, "method": "labels", "flagged": False}
            counts["labelled"] += 1
        else:
            pending.append({"id": note.source, "text": note.text})
    if pending:
        classified, receipt = (classifier or note_parts.classify)(pending, cfg=cfg)
        counts["classified"] = len(pending)
        counts["classification"] = receipt
        partitions.update(classified)
    checking = [{"id": note.source, "text": note.text, "partition": partitions[note.source],
                 "source_ref": note.target, "source_excerpt": source_excerpt(db, note)}
                for note in notes if note.source in partitions
                and ((partitions[note.source].get("verification") or {}).get("version") != note_verification.VERSION
                     or (partitions[note.source].get("verification") or {}).get("failure"))]
    if checking:
        verified, receipt = (verifier or note_verification.verify)(checking, cfg=cfg)
        partitions.update(verified)
        counts["verification"] = receipt
        counts["verification_attempted"] = len(checking)
        counts["verified"] = sum(not (p.get("verification") or {}).get("failure") for p in verified.values())
    # Insert own words before summaries so their exact quotes can verify.
    for note in notes:
        partition = partitions.get(note.source)
        if not partition:
            continue
        checked = note_verification.admitted(note.text, partition)
        if any(request["id"] == note.source for request in checking):
            counts["spans_to_l1"] += sum(s["kind"] == "dan" and s.get("typed_kind") in ("summary", "overview")
                                         and bool(s["text"].strip()) for s in checked)
            counts["spans_to_l3"] += sum(s["kind"] != "dan" and s.get("typed_kind") == "dan"
                                         and bool(s["text"].strip()) for s in checked)
        if not any(span["kind"] == "dan" and span["text"].strip() for span in partition["spans"]):
            # A changed note that no longer contains own words must not verify
            # its new summary against the obsolete own-words revision.
            own_key = refs.note_ref(note.source, "dan")
            if db.chunk_by_ref(own_key):
                migrated(remove_doc(db, own_key, report_revoked=True))
                if 1 not in counts["levels_changed"]:
                    counts["levels_changed"].append(1)
        expected = set()
        for doc, chunks, linked in documents(db, note, partition):
            if doc["level"] != 1 and retention.is_expired(
                    doc["level"], doc["event_ts"], doc.get("modified_ts"), now, cfg, admission=True):
                continue
            expected.add(doc["key"])
            if doc["level"] == 1:
                changed, migration = replace_doc(db, {**doc, "chunks": chunks, "edges": linked},
                                                  retain_unclear=False)
                migrated(migration)
            else:
                changed = db.upsert_doc(doc, chunks, linked)
            counts["changed"] += changed
            if changed and doc["level"] not in counts["levels_changed"]:
                counts["levels_changed"].append(doc["level"])
            if doc["level"] == 1:
                counts["l1_spans"] += sum(s["kind"] == "dan" and bool(s["text"].strip())
                                          for s in partition["spans"])
            else:
                counts["l3_parts"] += sum(s["kind"] != "dan" and bool(s["text"].strip())
                                          for s in partition["spans"])
            edges.copy_of(db, doc["key"])
        for part in ("dan", "summary"):
            key = refs.note_ref(note.source, part)
            if key not in expected:
                store.delete_doc(db, key)
        if partition["flagged"]:
            counts["flagged"].append({"source": note.source, "why": partition.get("failure")})
        if (partition.get("verification") or {}).get("failure"):
            counts["flagged"].append({"source": note.source,
                                      "why": partition["verification"]["failure"], "stage": "verification"})
        # Coverage stores offsets and exact text, not merely a model assertion.
        store.set_meta(db, coverage_key(note.source), store.json_text(
            {"version": note_parts.VERSION, "sha": note.sha, "fingerprint": coverage[note.source],
             "flagged": partition["flagged"], "failure": partition.get("failure"), "partition": partition}))
        db.commit()
    present = {refs.note_ref(note.source, part) for note in notes for part in ("dan", "summary")}
    for row in db.execute("SELECT key FROM docs WHERE substr(key,1,9)='app-note:'").fetchall():
        if row[0] not in present:
            if row[0].endswith("#dan"):
                migrated(remove_doc(db, row[0], report_revoked=True))
            else:
                store.delete_doc(db, row[0])
    if counts["migration"]["copies_rebuilt"]:
        edges.copy_of(db)
    counts["after"] = inventory(db)
    store.set_meta(db, "app_notes_scan_at", int(time.time() * 1000))
    store.set_meta(db, "app_notes_last", store.json_text(counts))
    db.commit()
    return counts
