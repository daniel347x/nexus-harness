"""Read-only App note sources, exact authorship admission and owned note edges.

Coverage is independent of History and stars: retained notes, saved views,
Recent roots and session notes are read on every ingest. Only a changed note
hash needs classification. No App store or History record is ever written.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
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
    parts: list[dict] | None = None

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


def _mark_page_rows(page):
    """The rows of one Room note page: Room answers `items=[...]` at the top level, `data` is null or carries the same list."""
    holders = [page.get("data"), page] if isinstance(page, dict) else [page]
    for holder in holders:
        if isinstance(holder, list):
            return holder
        if isinstance(holder, dict):
            for name in ("rows", "marks", "notes", "items", "results"):
                if isinstance(holder.get(name), list):
                    return holder[name]
    return []


def _page_more(page):
    """Whether one Room note page names another page after it."""
    data = page.get("data") if isinstance(page, dict) else None
    marker = page.get("has_more", page.get("more")) if isinstance(page, dict) else None
    if marker is None and isinstance(data, dict):
        marker = data.get("has_more", data.get("more"))
    return bool(marker)


def _page_cursor(page):
    """The cursor one Room note page names for the next page."""
    data = page.get("data") if isinstance(page, dict) else None
    for holder in (page, data):
        if isinstance(holder, dict):
            for name in ("next_cursor", "cursor"):
                if holder.get(name) is not None:
                    return holder[name]
    return None


def _raise_mark_page(page):
    """Fail closed on one refused Room note page; a pending migration keeps its own error."""
    from engine.mark import MarkMigrationPendingError
    error = page.get("error") if isinstance(page, dict) else None
    code = error.get("code") if isinstance(error, dict) else error
    message = error.get("message") if isinstance(error, dict) else page.get("message")
    if code == "mark_migration_pending" or message == "mark_migration_pending":
        raise MarkMigrationPendingError(message or "mark_migration_pending")
    raise RuntimeError(message or code or "the mark store could not be read")


# @beacon[
#   id=opc-memory@app_notes.read_sources,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Reads every live nonempty App note only through Room.notes(state="live", include_parts=True), paged to the last page, with zero JSON or MarkStore read: turn and session notes resolve engine strictly from Room.session(sid, live=False) once per session id (never guessing from ID prefix; not_found emits honest engine-free keys with target=None/session=None on turns), structured mark_note_parts ride along on Note.parts, and each saved/recent view resolves its root_handle from Room.view once per view. An unmigrated store raises MarkMigrationPendingError instead of an empty note list.,
# ]
def read_sources(settings=None, *, room=None) -> list[Note]:
    owned = room is None
    if owned:
        from engine.room import Room
        room = Room.open()
    try:
        rows, cursor = [], None
        while True:
            page = room.notes(state="live", include_parts=True, limit=100, cursor=cursor)
            if page.get("ok") is False or page.get("error"):
                _raise_mark_page(page)
            rows.extend(_mark_page_rows(page))
            if not _page_more(page):
                break
            cursor = _page_cursor(page)
        from engine.mark import addresses
        result, view_roots, session_engines = [], {}, {}

        def _session_engine(sid: str) -> str | None:
            if sid not in session_engines:
                ans = room.session(sid, live=False)
                if not isinstance(ans, dict):
                    raise RuntimeError(f"Room.session({sid!r}) returned malformed reply")
                if ans.get("ok") is True:
                    data = ans.get("data")
                    engine = data.get("engine") if isinstance(data, dict) else None
                    if engine is None:
                        session_engines[sid] = None
                    elif isinstance(engine, str) and engine in addresses.ENGINES:
                        session_engines[sid] = engine
                    else:
                        raise RuntimeError(f"Room.session({sid!r}) returned unknown engine: {engine!r}")
                else:
                    err = ans.get("error")
                    code = ans.get("code") or (err.get("code") if isinstance(err, dict) else None)
                    if code == "not_found":
                        session_engines[sid] = None
                    else:
                        msg = ans.get("message") or (err.get("message") if isinstance(err, dict) else str(err))
                        raise RuntimeError(f"Room.session({sid!r}) failed ({code}): {msg}")
            return session_engines[sid]

        for row in rows:
            if not isinstance(row, dict):
                continue
            text = row.get("text")
            if not isinstance(text, str) or not text.strip():
                continue
            kind, subject, ident = row.get("subject_kind"), row.get("subject"), row.get("subject_id") or ""
            target = session = handle = None
            if kind == "turn":
                sid = addresses.parse_mark_address(subject).session_id
                engine = _session_engine(sid)
                if engine is not None:
                    source = addresses.to_wire(subject, engine=engine)
                    identity = refs.item_target(source)
                    target = identity["ref"]
                    session = identity["history_key"]
                else:
                    source = addresses.to_wire(subject)
            elif kind == "session":
                sid = addresses.parse_mark_address(subject).session_id
                engine = _session_engine(sid)
                source = addresses.to_wire(subject, engine=engine)
                target = source
                session = source.removeprefix("session:")
            elif kind in ("view_saved", "view_recent"):
                source = ("view:" if kind == "view_saved" else "view:recent:") + ident
                if ident not in view_roots:
                    response = room.view(ident)
                    data = (response.get("data") if isinstance(response, dict) else None) or {}
                    view_roots[ident] = data.get("root_ref")
                handle = view_roots[ident]
            elif kind == "program":
                source = addresses.to_wire(subject)
            else:
                continue
            result.append(Note(source=source, text=text, entry={"noted": row.get("noted_at")},
                               path="engine:mark_notes", target=target, session=session,
                               root_handle=handle, parts=list(row.get("parts") or [])))
        return result
    finally:
        if owned:
            room.store.close()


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


def resolve_roots(db, notes, *, resolver=None, room=None, cfg=None):
    """Resolve View handles via Room.program / Room.programs or already-indexed docs (fail loudly on errors)."""
    handles = sorted({note.root_handle for note in notes if note.root_handle})
    resolved: dict[str, str] = {}
    pending: list[str] = []
    for handle in handles:
        cached_row = store.get_source_watermark(db, "app_note_root", handle)
        cached = cached_row.get("signature") if cached_row else None
        if cached:
            resolved[handle] = cached
        else:
            pending.append(handle)
    if pending:
        if resolver is not None:
            for handle in pending:
                root = resolver(handle)
                if isinstance(root, dict) and not root.get("error") and root.get("id"):
                    resolved[handle] = "wf:" + str(root["id"])
                    store.set_source_watermark(db, "app_note_root", handle, signature=resolved[handle])
        else:
            owned_room = None
            if room is None:
                from engine.room import Room
                room = owned_room = Room.open(
                    cfg.get("engine_store_path") if isinstance(cfg, dict) else None
                )
            try:
                for handle in pending:
                    if re.fullmatch(r"\[ap:[A-Za-z0-9]{4,8}\]", handle):
                        ans = room.program(handle, live=False)
                        if not isinstance(ans, dict):
                            raise RuntimeError(f"room_program_failed: {handle}: non-dict response")
                        if ans.get("ok") is False or ans.get("error"):
                            err = ans.get("error")
                            code = err.get("code") if isinstance(err, dict) else err
                            if code == "not_found":
                                continue
                            raise RuntimeError(f"room_program_failed: {handle}: {err}")
                        data = ans.get("data") or {}
                        target = (
                            "wf:" + str(data["root_uuid"])
                            if data.get("root_uuid")
                            else ("program:" + str(data["id"]) if data.get("id") else None)
                        )
                        if target:
                            resolved[handle] = target
                            store.set_source_watermark(db, "app_note_root", handle, signature=target)
            finally:
                if owned_room is not None:
                    owned_room.store.close()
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
#   comment=Builds L1 note words strictly from structured Note.parts or deterministic note_parts.labelled Dan spans and never promotes model-classified spans to L1; all model-classified spans remain L3 note-summary.,
# ]
def documents(db, note, partition):
    """Admit L1 strictly from structured_parts or deterministic writer labels; never promote model spans."""
    method = partition.get("method")
    if method == "structured_parts":
        verified = note_verification.admitted(note.text, partition)
        l1_spans = [s for s in verified if s["kind"] == "dan"]
        l3_spans = [s for s in verified if s["kind"] != "dan"]
    elif method == "labels":
        labelled_spans = note_parts.labelled(note.text) or []
        verified = note_parts.verify(note.text, partition["spans"])
        l1_spans = [
            s for s in verified
            if s["kind"] == "dan"
            and any(
                ls["kind"] == "dan" and ls["start"] <= s["start"] and s["end"] <= ls["end"]
                for ls in labelled_spans
            )
        ]
        l1_ranges = {(s["start"], s["end"]) for s in l1_spans}
        l3_spans = [s for s in verified if (s["start"], s["end"]) not in l1_ranges]
    else:
        # Model-classified / verified spans are NEVER promoted to L1.
        verified = note_parts.verify(note.text, partition["spans"])
        l1_spans = []
        l3_spans = [dict(s, kind="summary") for s in verified]

    common = {"source": "app-note", "source_key": note.source, "note_sha": note.sha,
              "store_path": note.path,
              "root_key": (note.source.removeprefix("view:recent:") if note.source.startswith("view:recent:")
                           else note.source.removeprefix("view:") if note.source.startswith("view:") else None),
               "partition_version": note_parts.VERSION, "classification": method,
               "verification": partition.get("verification"),
              "flagged": partition["flagged"], "date_unknown": not bool(note.date),
              "noted": note.entry.get("noted"), "target": note.target,
              "root_handle": note.root_handle,
              "spans": [{k: v for k, v in span.items() if k != "text"} for span in verified]}
    if partition.get("failure"):
        common["classification_failure"] = partition["failure"]
    if note.target and note.target.startswith("h:"):
        common["history_key"], common["message_id"] = refs.history_parts(note.target)
    groups = {
        "dan": content_spans(l1_spans, "dan"),
        "summary": content_spans(l3_spans, "summary"),
    }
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


def _structured_partition(note):
    """Typed mark_note_parts as one exact partition, or None when the note carries no usable parts.

    The parts already carry their authorship, so no label scraping, model classification or
    independent verification call is needed; `note_verification.admitted` still re-checks the
    exact covering, the digest and every Dan decision before any L1 word is admitted.
    """
    parts = note.parts
    if not isinstance(parts, list) or not parts:
        return None
    first = parts[0]
    # A single human_typed "dan" part is only a genuine manual note when it carries no writer
    # scaffold: a label line or envelope means the page saved generated prose as one part, so the
    # note must go through note_parts.labelled/classify and verification instead of auto-L1.
    if (len(parts) == 1 and isinstance(first, dict) and first.get("kind") == "dan"
            and first.get("authorship_source") == "human_typed"
            and isinstance(first.get("text"), str)
            and any(marker in first["text"] for marker in ("**Dan's words:**", "**Topic summary:**",
                                                           "**Opening overview:**", "<!-- app-note-parts:v1"))):
        return None
    spans, cursor = [], 0
    for part in parts:
        if not isinstance(part, dict):
            return None
        kind, source, text = part.get("kind"), part.get("authorship_source"), part.get("text")
        if kind not in ("dan", "summary", "overview"):
            return None
        if source not in ("human_typed", "writer_structured", "model_verified"):
            return None
        if not isinstance(text, str) or not text:
            return None
        # Model-verified parts are never promoted to L1; keep them strictly at L3.
        admitted_kind = "summary" if (kind == "dan" and source == "model_verified") else kind
        spans.append({"kind": admitted_kind, "start": cursor, "end": cursor + len(text), "text": text,
                      "typed_kind": kind,
                      "authorship": {"version": note_verification.VERSION,
                                     "decision": "confirmed" if admitted_kind == "dan" else "not nominated",
                                     "reason": f"Structured mark_note_parts ({source})."}})
        cursor += len(text)
    if cursor != len(note.text) or "".join(p["text"] for p in parts) != note.text:
        return None
    return {"spans": spans, "method": "structured_parts", "flagged": False,
            "verification": {"version": note_verification.VERSION, "sha": note.sha,
                             "method": "structured_parts", "failure": None}}


# @beacon[
#   id=opc-memory@app_notes.ingest,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Ingests App notes with exact typing and an independent authorship check; a note carrying structured mark_note_parts is partitioned from those parts directly, never from label/divider scraping or a model classification, while legacy notes keep that path. Keeps all L1 spans and undated L3 summaries while skipping dated L3 summaries past L3's retention window; strictly migrates L1 quotation edges before summaries and reports before and after counts decisions and revoked edges without writing App stores.,
# ]
def ingest(args, cfg, *, notes=None, classifier=None, verifier=None, resolver=None, room=None) -> dict:
    """The CLI's ingest lock covers typing, independent verification and index writes."""
    from memory.l1_migration import remove_doc, replace_doc
    db = args.store
    now = int(getattr(args, "now_ms", None) or time.time() * 1000)
    notes = read_sources(room=room) if notes is None else notes
    resolve_roots(db, notes, resolver=resolver, room=room, cfg=cfg)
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
        previous_row = store.get_source_watermark(db, "app_notes", coverage_key(note.source))
        previous = (json.loads(previous_row["payload_json"])
                    if previous_row and previous_row.get("payload_json") else {})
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
        structured = _structured_partition(note)
        if structured is not None:
            partitions[note.source] = structured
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
        if partition.get("method") not in ("structured_parts", "labels") or not any(
                span["kind"] == "dan" and span["text"].strip() for span in partition["spans"]):
            # A changed or model-classified note never holds an L1 own-words doc.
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
        store.set_source_watermark(
            db, "app_notes", coverage_key(note.source),
            signature=coverage[note.source],
            payload_json=store.json_text(
                {"version": note_parts.VERSION, "sha": note.sha, "fingerprint": coverage[note.source],
                 "flagged": partition["flagged"], "failure": partition.get("failure"),
                 "partition": partition}))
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
    store.set_watermark(db, "app_notes", scan_ts=int(time.time() * 1000),
                        last_counts_json=store.json_text(counts))
    db.commit()
    return counts
