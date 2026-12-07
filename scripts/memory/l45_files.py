"""Claims and Desk rulings from pinned nexus-data Git snapshots, never writers."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime
import re
import time

from memory import edges, formats, quote, retention, store
from memory import l2_sessions as pages
from memory.l3_nexus import GitRead
from memory.labels import NY


def edge(src, rel, dst, level, *, dst_level=None, how="declared", ts=None):
    return {"src": src, "rel": rel, "dst": dst, "src_level": level,
            "dst_level": dst_level, "how": how, "ts": ts}


def program_ref(value):
    return value if str(value).startswith("[ap:") else f"[ap:{value}]"


def verified_quote(db, text, ref):
    """The named L1 turn must still hold the exact quotation and its class."""
    source = db.chunk_by_ref(ref) if ref else None
    return bool(source and source["level"] == 1 and source["class"] in ("said", "relayed")
                and quote.check(text, db.doc_text(ref))
                and quote.find(db, text, source_ref=ref).found)


def replace_document(db, built):
    """Replace file-declared edges while retaining stamps owned by other pages."""
    doc, chunks, linked = built
    previous = db.execute("SELECT content_sha FROM docs WHERE key=?", (doc["key"],)).fetchone()
    if previous and previous[0] == doc["content_sha"]:
        return False
    db.execute("SAVEPOINT l45_document")
    try:
        page_stamps = [dict(row) for row in db.execute(
            "SELECT * FROM edges WHERE src=? AND rel='appears_in' AND dst<>?",
            (doc["key"], doc["key"]))]
        db.execute("DELETE FROM edges WHERE src=? AND how='declared'", (doc["key"],))
        changed = pages.write_doc(db, built)
        store.add_edges(db, page_stamps)
        db.execute("RELEASE l45_document")
        return changed
    except BaseException:
        db.execute("ROLLBACK TO l45_document")
        db.execute("RELEASE l45_document")
        raise


# @beacon[
#   id=opc-memory@claim_document,
#   slice_labels=opc-memory-time,
#   kind=ast,
#   comment=Builds the current L4 claim and verified quotation edges dated by said_at rather than written.at; composition metadata remains separate from its event date.,
# ]
def claim_document(db, claim, topic, path, modified):
    meta = deepcopy({key: value for key, value in claim.items() if key != "heading"})
    key = "claim:" + claim["id"]
    linked, quote_texts = [], []
    failed = False
    for item in meta.get("quotes", []):
        item["verified"] = verified_quote(db, item.get("text", ""), item.get("ref"))
        failed |= not item["verified"]
        quote_texts.append('"' + item.get("text", "") + '"')
        if item["verified"]:
            linked.append(edge(key + "¶1", "quotes", item["ref"], 4, dst_level=1,
                               how="verified", ts=pages.timestamp(item.get("said_at"))))
    if failed:
        meta["unverified"] = True
    else:
        meta.pop("unverified", None)
    chunks = [{"seq": 0, "text": claim["heading"], "class": "claim", "retrievable": 1},
              {"seq": 1, "text": " · ".join(quote_texts), "class": "claim", "retrievable": 1}]
    for chunk in chunks:
        chunk["text"], stamped = edges.cut_stamps(chunk["text"], key, 4)
        linked.extend(stamped)
        linked.extend(edges.mentions(chunk["text"], f"{key}¶{chunk['seq']}", 4))
    for replaced in meta.get("supersedes", []):
        linked.append(edge(key, "supersedes", "claim:" + replaced.removeprefix("claim:"), 4, dst_level=4))
    if meta.get("topic"):
        linked.append(edge(key, "about", "topic:" + meta["topic"], 4))
    programs = meta.get("programs", [])
    for program in programs:
        linked.append(edge(key, "about", "program:" + program_ref(program), 4))
    # The embedder groups claim docs by source path into a topic page.
    meta["topic_title"], meta["topic_header"] = topic["title"], topic["header"]
    doc = {"key": key, "level": 4, "author": "claim-writer", "kind": "claim",
           "title": chunks[0]["text"], "state": meta.get("state"),
           "program": program_ref(programs[0]) if programs else None, "path": path,
           "event_ts": pages.timestamp(meta.get("said_at")), "modified_ts": modified, "meta_json": meta}
    return pages.finish_doc(doc, chunks, linked)


# @beacon[
#   id=opc-memory@ruling_document,
#   slice_labels=opc-memory-time,opc-desk-rulings,
#   kind=ast,
#   comment=Builds current L5 ruling text and evidence edges at written.at while retaining current state grill notes and delivery metadata; no past ruling version is selected.,
# ]
def ruling_document(db, ruling, path, modified):
    meta = deepcopy({key: value for key, value in ruling.items() if key not in {"title", "notes"}})
    key, ts = "ruling:" + ruling["id"], pages.timestamp((ruling.get("written") or {}).get("at"))
    program = (ruling.get("item") or {}).get("program")
    summary = f"Q: {ruling.get('question', '')} · Ruled ({ruling.get('outcome', '')}): {ruling.get('ruling', '')}"
    if ruling.get("recommend") is not None:
        summary += " · Recommended: " + ruling["recommend"]
    date = datetime.fromtimestamp(ts / 1000, NY).strftime("%Y-%m-%d")
    context = f"Desk ruling {ruling['id']} on {program or '(none)'} · {date} · outcome {ruling.get('outcome', '')}"
    chunks = [{"seq": 0, "text": context, "class": "context", "retrievable": 0},
              {"seq": 1, "text": summary, "class": "ruling", "retrievable": 1}]
    linked = []
    notes = ruling.get("notes", [])
    for seq, note in enumerate(notes, 2):
        chunks.append({"seq": seq, "text": formats.render_grill_note(note), "class": "note",
                       "retrievable": int(bool(note.get("load_bearing")))})
        linked.append(edge(key, "owns", f"{key}¶{seq}", 5, dst_level=5, ts=ts))
    for chunk in chunks:
        chunk["text"], stamped = edges.cut_stamps(chunk["text"], key, 5)
        linked.extend(stamped)
        if chunk["class"] != "context":
            linked.extend(edges.mentions(chunk["text"], f"{key}¶{chunk['seq']}", 5, ts))
    for rest in meta.get("rests_on", []):
        target = rest["ref"] if isinstance(rest, dict) else rest
        matching = [note for note in notes if note.get("basis") == "quoted"
                    and note.get("load_bearing") and note.get("ref") == target and note.get("quote")]
        verified = any(
            quote.check(note["quote"], db.doc_text(target)) and
            (verified_quote(db, note["quote"], target) if target.startswith("h:") else
             quote.find(db, note["quote"], source_ref=rest.get("climbs_to")).found)
            for note in matching)
        if isinstance(rest, dict):
            rest["verified"] = verified
        linked.append(edge(key, "rests_on", target, 5,
                           dst_level=rest.get("level") if isinstance(rest, dict) else None,
                           how="verified" if verified else "declared", ts=ts))
    item = (meta.get("item") or {}).get("ref")
    if item:
        linked.append(edge(key, "for_item", "item:" + item, 5, ts=ts))
    for other in meta.get("see_also", []):
        target = other.get("ref") if isinstance(other, dict) else other
        linked.append(edge(key, "see_also", "ruling:" + target.removeprefix("ruling:"), 5, dst_level=5, ts=ts))
    if program:
        linked.append(edge(key, "about", "program:" + program_ref(program), 5, ts=ts))
    title, stamped_title = edges.cut_stamps(ruling["title"], key, 5)
    linked.extend(stamped_title)
    doc = {"key": key, "level": 5, "author": "desk", "kind": "ruling",
           "title": title, "state": meta.get("state"), "program": program,
           "path": path, "event_ts": ts, "modified_ts": modified, "meta_json": meta}
    return pages.finish_doc(doc, chunks, linked)


def _ingest(args, cfg, level, *, repo=None):
    db, reader = args.store, repo or GitRead(cfg["nexus_data"])
    now = int(getattr(args, "now_ms", None) or time.time() * 1000)
    own_watermark = f"l{level}_commit"
    previous = store.get_meta(db, own_watermark)
    prefix = "memory/claims" if level == 4 else "memory/rulings"
    paths = reader.changed(previous, full=getattr(args, "full", False), roots=(prefix,))
    pattern = r"memory/claims/[^/]+\.md" if level == 4 else r"memory/rulings/.+\.md"
    paths = [path for path in paths if re.fullmatch(pattern, path)]
    files = reader.read(paths)
    modified = reader.modified([path for path, text in files.items() if text is not None])
    counts = {"files": len(paths), "documents": 0, "unchanged": 0, "deleted": 0,
              "commit": reader.sha}
    for path, text in files.items():
        retained = []
        if text is not None:
            if level == 4:
                topic = formats.parse_topic_file(text)
                built_docs = [claim_document(db, claim, topic, path, modified.get(path, 0))
                              for claim in topic["claims"]]
            else:
                built_docs = [ruling_document(db, formats.parse_ruling_file(text),
                                              path, modified.get(path, 0))]
            for built in built_docs:
                if retention.is_expired(level, built[0]["event_ts"], built[0].get("modified_ts"),
                                        now, cfg, admission=True):
                    counts["expired_skipped"] = counts.get("expired_skipped", 0) + 1
                    continue
                retained.append(built[0]["key"])
                if replace_document(db, built):
                    counts["documents"] += 1
                else:
                    counts["unchanged"] += 1
        vanished = [row[0] for row in db.execute("SELECT key FROM docs WHERE level=? AND path=?", (level, path))
                    if row[0] not in retained]
        for key in vanished:
            page_stamps = [dict(row) for row in db.execute(
                "SELECT * FROM edges WHERE src=? AND rel='appears_in' AND dst<>?", (key, key))]
            db.execute("DELETE FROM edges WHERE src=? AND how='declared'", (key,))
            store.delete_doc(db, key)
            store.add_edges(db, page_stamps)
        counts["deleted"] += len(vanished)
    if previous != reader.sha:
        store.set_meta(db, own_watermark, reader.sha)
    other = store.get_meta(db, f"l{5 if level == 4 else 4}_commit")
    if other == reader.sha and store.get_meta(db, "l45_commit") != reader.sha:
        store.set_meta(db, "l45_commit", reader.sha)
    db.commit()
    return counts


# @beacon[
#   id=opc-memory@l4_ingest_claims,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Reads changed claim topic files from pinned Git blobs through the shared parser and rechecks every quotation against its named level-one turn; claims and their declared relationships stay level four.,
# ]
def ingest_claims(args, cfg, *, repo=None):
    return _ingest(args, cfg, 4, repo=repo)


# @beacon[
#   id=opc-memory@l5_ingest_rulings,
#   slice_labels=opc-memory,opc-desk-rulings,
#   kind=ast,
#   comment=Reads changed ruling files from pinned Git blobs through the shared parser, skipping sources past L5's retention window and indexing summaries and load-bearing grill notes with owned evidence edges and an independent level-five watermark.,
# ]
def ingest_rulings(args, cfg, *, repo=None):
    return _ingest(args, cfg, 5, repo=repo)
