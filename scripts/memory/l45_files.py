"""SQLite-backed L4 claims and DB-backed L5 Desk rulings, never authoritative writers."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime
from pathlib import Path
import time

from engine.desk import Desk
from memory import edges, formats, quote, retention, store, vocab
from memory import l2_sessions as pages
from memory.claims_store import ClaimsStore
from memory.labels import NY

L5_PAGE_SIZE = 200
L5_INCREMENTAL_PAGES = 5


def edge(src, rel, dst, level, *, dst_level=None, how="declared", ts=None, meta_json=None):
    item = {"src": src, "rel": rel, "dst": dst, "src_level": level,
            "dst_level": dst_level, "how": how, "ts": ts}
    if meta_json is not None:
        item["meta_json"] = meta_json
    return item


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
#   comment=Builds the current L4 claim from ClaimsStore claim and topic rows (no header column) and its verified quotation edges dated by said_at rather than written.at; composition metadata remains separate from its event date.,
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
                               how="verified", ts=pages.timestamp(item.get("said_at") or meta.get("said_at"))))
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
    # The embedder groups claim docs by source path into a topic page; the locked
    # claims schema keeps only the topic's slug, title and update clock.
    title = (topic or {}).get("title") or meta.get("topic") or ""
    header = (topic or {}).get("header") or (f"> {title}" if title else "")
    meta["topic_title"], meta["topic_header"] = title, header
    doc = {"key": key, "level": 4, "author": "claim-writer", "kind": "claim",
           "title": chunks[0]["text"], "adjudication_state": meta.get("state"),
           "program": program_ref(programs[0]) if programs else None, "path": path,
           "event_ts": pages.timestamp(meta.get("said_at")), "modified_ts": modified, "meta_json": meta}
    return pages.finish_doc(doc, chunks, linked)


# @beacon[
#   id=opc-memory@ruling_document,
#   slice_labels=opc-memory-time,opc-desk-rulings,
#   kind=ast,
#   comment=Builds DB-backed L5 docs at desk:DR ids with the authoritative update clock; filters the raw Desk state into the locked v3 adjudication_state while the raw state stays verbatim in meta_json, and content fingerprints include current fate delivery and report metadata while immutable summary and grill text keep page_sha and existing vectors unchanged; a verified rests_on edge carries its exact quotation in edge metadata, chosen from a note whose quotation actually verifies, so a later level-one rechunk can recover it without guessing.,
# ]
def ruling_document(db, ruling, path=None, modified=0):
    """Build L5 text and keep the exact verified rests_on quotation on its edge for L1 migrations."""
    meta = deepcopy({key: value for key, value in ruling.items() if key not in {"title", "notes"}})
    # Desk rulings legitimately use confirmed/overruled, which the locked v3
    # adjudication_state CHECK does not allow; the raw state stays in meta_json.
    raw_state = meta.get("state")
    adj_state = raw_state if raw_state in vocab.load_vocab().adjudication_states else None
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
        climbs_to = rest.get("climbs_to") if isinstance(rest, dict) else None
        matching = [note for note in notes if note.get("basis") == "quoted"
                    and note.get("load_bearing") and note.get("ref") == target and note.get("quote")]
        chosen = next((note for note in matching
                       if quote.check(note["quote"], db.doc_text(target)) and
                       (verified_quote(db, note["quote"], target) if target.startswith("h:") else
                        quote.find(db, note["quote"], source_ref=climbs_to).found)), None)
        verified = chosen is not None
        if isinstance(rest, dict):
            rest["verified"] = verified
        linked.append(edge(key, "rests_on", target, 5,
                           dst_level=rest.get("level") if isinstance(rest, dict) else None,
                           how="verified" if verified else "declared", ts=ts,
                           meta_json={"quote": chosen["quote"]} if chosen else None))
    item = (meta.get("item") or {}).get("ref")
    if item:
        linked.append(edge(key, "for_item", "item:" + item, 5, ts=ts))
    for other in meta.get("see_also", []):
        target = other.get("ref") if isinstance(other, dict) else other
        linked.append(edge(key, "see_also", "ruling:" + target.removeprefix("ruling:"), 5, dst_level=5, ts=ts))
    if program:
        linked.append(edge(key, "about", "program:" + program_ref(program), 5, ts=ts))
    title, stamped_title = edges.cut_stamps(ruling.get("title") or "", key, 5)
    linked.extend(stamped_title)
    doc = {"key": key, "level": 5, "author": "desk", "kind": "ruling",
           "title": title, "adjudication_state": adj_state, "program": program,
           "path": path if path is not None else "desk:" + ruling["id"],
           "event_ts": ts, "modified_ts": modified, "meta_json": meta}
    return pages.finish_doc(doc, chunks, linked)


def _claims_db_path(cfg) -> Path | None:
    """The durable claims authority from config, or None when no path is configured."""
    raw = cfg.get("claims_db_path")
    if raw:
        return Path(raw).expanduser()
    state_dir = cfg.get("state_dir")
    if state_dir:
        return Path(state_dir).expanduser() / "claims.sqlite3"
    return None


def _delete_claim(db, key):
    """Remove a derived L4 claim, not another page's external appears_in stamp."""
    if db.execute("SELECT 1 FROM docs WHERE key=?", (key,)).fetchone() is None:
        return False
    stamps = [dict(r) for r in db.execute(
        "SELECT * FROM edges WHERE src=? AND rel='appears_in' AND dst<>?", (key, key))]
    had_vectors = db.execute(
        "SELECT 1 FROM vec JOIN chunks USING(chunk_id) JOIN docs USING(doc_id) WHERE key=? LIMIT 1",
        (key,)).fetchone() is not None
    db.execute("DELETE FROM edges WHERE src=? AND how='declared'", (key,))
    store.delete_doc(db, key)
    store.add_edges(db, stamps)
    if had_vectors:
        store.bump_vec_generation(db)
    return True


# @beacon[
#   id=opc-memory@l4_ingest_claims,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Ingests the sole ClaimsStore authority incrementally by (store_id, updated_seq), rechecks every quotation against its named level-one turn and records ingest_watermarks('l4_claims'); zero Git or Markdown reads and the repository argument is accepted and ignored.,
# ]
def ingest_claims(args, cfg, *, claims=None, repo=None):
    """Ingest the sole ClaimsStore authority; repo is ignored, never a fallback source."""
    db = args.store
    now = int(getattr(args, "now_ms", None) or time.time() * 1000)
    owned = claims is None
    if owned:
        path = _claims_db_path(cfg)
        if path is None or not path.is_file():
            return {"mode": "absent", "documents": 0, "unchanged": 0,
                    "deleted": 0, "expired_skipped": 0}
        claims = ClaimsStore(path)
    try:
        wm = store.get_watermark(db, "l4_claims") or {}
        prev_id = wm.get("store_id")
        prev_seq = int(wm.get("cursor_int") or 0)
        delta = claims.changed_since(prev_id, prev_seq, full=bool(getattr(args, "full", False)))
        identity, seq, full_rebuild = delta["store_id"], int(delta["seq"]), bool(delta["full_rebuild"])
        topics, rows = delta["topics"], delta["claims"]
        counts = {"mode": "rebuild" if full_rebuild else "incremental", "documents": 0,
                  "unchanged": 0, "deleted": 0, "expired_skipped": 0,
                  "store_id": identity, "seq": seq}
        if not full_rebuild and not rows and prev_id == identity and prev_seq == seq:
            return counts  # Caught-up run performs zero index writes, including watermarks.
        seen: set[str] = set()
        for claim in rows:
            slug = claim.get("topic") or ""
            topic = topics.get(slug) or {"slug": slug, "title": slug}
            source_path = f"memory/claims/{slug}.md" if slug else "claims:" + claim["id"]
            modified = int(claim.get("updated_at_ms") or 0)
            built = claim_document(db, claim, topic, source_path, modified)
            if retention.is_expired(4, built[0]["event_ts"], built[0].get("modified_ts"),
                                    now, cfg, admission=True):
                counts["expired_skipped"] += 1
                if not full_rebuild:
                    counts["deleted"] += int(_delete_claim(db, built[0]["key"]))
                continue
            seen.add(built[0]["key"])
            if replace_document(db, built):
                counts["documents"] += 1
            else:
                counts["unchanged"] += 1
        if full_rebuild:
            existing = {r[0] for r in db.execute("SELECT key FROM docs WHERE level=4")}
            for key in sorted(existing - seen):
                counts["deleted"] += int(_delete_claim(db, key))
        store.set_watermark(db, "l4_claims", store_id=identity, cursor_int=seq,
                            last_counts_json=store.json_text(counts))
        db.commit()
        return counts
    finally:
        if owned:
            claims.close()


def _desk_clocks(snap, rulings):
    """Read SQL clocks alongside the legacy projection in the exact same page snapshot."""
    ids = [r["id"] for r in rulings]
    if not ids:
        return {}
    marks = ",".join("?" for _ in ids)
    return {r["ruling_id"]: dict(r) for r in snap.read(
        f"SELECT ruling_id, updated_at_ms, updated_seq FROM desk_rulings WHERE ruling_id IN ({marks})", ids)}


def _delete_ruling(db, key):
    """Remove a derived ruling, not another page's external appears_in stamp."""
    if db.execute("SELECT 1 FROM docs WHERE key=?", (key,)).fetchone() is None:
        return False
    stamps = [dict(r) for r in db.execute(
        "SELECT * FROM edges WHERE src=? AND rel='appears_in' AND dst<>?", (key, key))]
    had_vectors = db.execute(
        "SELECT 1 FROM vec JOIN chunks USING(chunk_id) JOIN docs USING(doc_id) WHERE key=? LIMIT 1",
        (key,)).fetchone() is not None
    db.execute("DELETE FROM edges WHERE src=? AND how='declared'", (key,))
    store.delete_doc(db, key)
    store.add_edges(db, stamps)
    if had_vectors:
        store.bump_vec_generation(db)
    return True


def _desk_watermark(db, identity, seq, chain):
    store.set_watermark(db, "l5_desk", store_id=identity, cursor_int=int(seq), chain_hash=chain)


def _begin_page(db):
    # replace_document uses savepoints: give them an outer transaction so document
    # writes and the page's progress marker cannot commit independently.
    if not db.in_transaction:
        db.execute("BEGIN")


def _admit_rulings(db, rulings, clocks, cutoff, counts, *, seen=None):
    for ruling in rulings:
        rid = ruling["id"]
        modified = clocks[rid]["updated_at_ms"]
        if cutoff is not None and modified < cutoff:
            counts["expired_skipped"] += 1
            if seen is not None:
                seen.discard(rid)
            else:
                counts["deleted"] += int(_delete_ruling(db, "ruling:" + rid))
            continue
        if seen is not None:
            seen.add(rid)
        built = ruling_document(db, ruling, modified=modified)
        counts["documents" if replace_document(db, built) else "unchanged"] += 1


class _DeskGenerationChanged(Exception):
    """A restore changed a page's previously witnessed source prefix; reconcile again."""


def _check_desk_prefix(desk, identity, seq, chain):
    source_id, maximum, witness, _ = desk.seq_witness(seq)
    if source_id != identity or maximum < seq or witness != chain:
        raise _DeskGenerationChanged


# @beacon[
#   id=opc-memory@l5_reconcile_rulings,
#   slice_labels=opc-memory,opc-desk-rulings,
#   kind=ast,
#   comment=Reconciles derived Desk L5 in four phases: retain a start witness and the ingest_watermarks('l5_desk') rebuild flag then keyset scan eligible rows then catch up the witnessed tail then atomically prune only Desk L5 and publish progress. Short source snapshots never span index writes; a second restore restarts the scan.,
# ]
def _rebuild_rulings(db, desk, cutoff):
    """Reconcile eligible L5 Desk rows completely before pruning or advancing progress."""
    for attempt in range(3):
        counts = dict(mode="rebuild", documents=0, unchanged=0, deleted=0, expired_skipped=0)
        # Phase 0: keep the prior watermark intact until Phase 3 commits.
        with desk.store.read_snapshot():
            identity, start_seq, _, start_chain = desk.seq_witness(0)
        store.set_watermark(db, "l5_desk", rebuild_in_progress=1)
        db.commit()
        seen, cursor_ms, cursor_id = set(), 0, ""
        try:
            # Phase 1: full eligible population, with equal timestamps ordered by id.
            while True:
                with desk.store.read_snapshot() as snap:
                    rulings = desk.eligible_page(
                        cutoff or 0, after_ms=cursor_ms, after_id=cursor_id, limit=L5_PAGE_SIZE)
                    clocks = _desk_clocks(snap, rulings)
                if not rulings:
                    break
                last = clocks[rulings[-1]["id"]]
                cursor_ms, cursor_id = last["updated_at_ms"], last["ruling_id"]
                _begin_page(db)
                _admit_rulings(db, rulings, clocks, cutoff, counts, seen=seen)
                db.commit()
            # Phase 2: changes that raced the eligible scan, including updates
            # that moved behind its keyset cursor. Every page checks the prefix.
            seq, chain = start_seq, start_chain
            while True:
                with desk.store.read_snapshot() as snap:
                    _check_desk_prefix(desk, identity, start_seq, start_chain)
                    _check_desk_prefix(desk, identity, seq, chain)
                    rulings, end, end_chain, page_id = desk.changes_since(seq, limit=L5_PAGE_SIZE)
                    clocks = _desk_clocks(snap, rulings)
                    if page_id != identity or end_chain is None:
                        raise _DeskGenerationChanged
                if rulings:
                    _begin_page(db)
                    _admit_rulings(db, rulings, clocks, cutoff, counts, seen=seen)
                    db.commit()
                seq, chain = end, end_chain
                if not rulings:
                    break
            # Phase 3: only Desk L5 rows, including pre-cutover Git paths.
            _begin_page(db)
            existing = {r[0] for r in db.execute(
                """SELECT key FROM docs WHERE level=5
                   AND (path LIKE 'desk:DR-%' OR path LIKE 'memory/rulings/%')""")}
            for key in sorted(existing - {"ruling:" + rid for rid in seen}):
                counts["deleted"] += int(_delete_ruling(db, key))
            _desk_watermark(db, identity, seq, chain)
            store.set_watermark(db, "l5_desk", rebuild_in_progress=0)
            db.commit()
            return {**counts, "store_id": identity, "seq": seq, "chain_hash": chain}
        except _DeskGenerationChanged:
            db.rollback()
            # Previously committed pages are derived and safe to revisit. The
            # flag still forces a complete reconciliation after interruption.
            if attempt == 2:
                raise RuntimeError("Desk source kept diverging during L5 reconciliation") from None
        except BaseException:
            db.rollback()
            raise


# @beacon[
#   id=opc-memory@l5_ingest_rulings,
#   slice_labels=opc-memory,opc-desk-rulings,
#   kind=ast,
#   comment=Requires the live Desk protocol and reads only structured Desk snapshot pages with SQL update clocks. Checks once for pre-fix verified ruling rests_on edges missing quote metadata and uses the existing four-phase L5 rebuild to repair them from structured notes or downgrade unverifiable edges, so later runs stay incremental and L1 can clear pending references without parsing prose. Otherwise commits nonce-chained incremental pages or reconciles restore skew through the same watermark path; never reads Git or a second ruling store and never prunes authoritative rows.,
# ]
def ingest_rulings(args, cfg, *, desk=None, repo=None):
    """Ingest the sole structured Desk authority and repair pre-fix quote metadata in one rebuild."""
    owned = desk is None
    if owned:
        desk = Desk.reader(cfg.get("engine_store_path"))
    try:
        desk.require_live()
        db = args.store
        now = int(getattr(args, "now_ms", None) or time.time() * 1000)
        cutoff = retention.cutoff_ms(5, now, cfg)
        wm = store.get_watermark(db, "l5_desk") or {}
        previous_id = wm.get("store_id")
        seq = int(wm.get("cursor_int") or 0)
        chain = wm.get("chain_hash")
        rebuild = bool(wm.get("rebuild_in_progress"))
        missing_quotes = db.execute("""SELECT 1 FROM edges
            WHERE src LIKE 'ruling:%' AND rel='rests_on' AND how='verified'
              AND (meta_json IS NULL OR meta_json='' OR meta_json='{}'
                   OR meta_json NOT LIKE '%"quote"%') LIMIT 1""").fetchone() is not None
        identity, maximum, witness, _ = desk.seq_witness(seq)
        incremental = (
            not getattr(args, "full", False) and not rebuild and not missing_quotes and previous_id == identity
            and seq <= maximum and (seq == 0 or witness is not None and witness == chain))
        if not incremental:
            return _rebuild_rulings(db, desk, cutoff)
        counts = dict(mode="incremental", documents=0, unchanged=0, deleted=0, expired_skipped=0)
        chain = "0" * 64 if seq == 0 else chain
        for _ in range(L5_INCREMENTAL_PAGES):
            try:
                with desk.store.read_snapshot() as snap:
                    _check_desk_prefix(desk, identity, seq, chain)
                    rulings, end, end_chain, page_id = desk.changes_since(seq, limit=L5_PAGE_SIZE)
                    clocks = _desk_clocks(snap, rulings)
                    if page_id != identity or end_chain is None:
                        raise _DeskGenerationChanged
            except _DeskGenerationChanged:
                return _rebuild_rulings(db, desk, cutoff)
            if not rulings and end == seq:
                break  # A caught-up run performs zero index writes, including watermarks.
            _begin_page(db)
            try:
                _admit_rulings(db, rulings, clocks, cutoff, counts)
                _desk_watermark(db, identity, end, end_chain)
                db.commit()
            except BaseException:
                db.rollback()
                raise
            seq, chain = end, end_chain
            if not rulings:
                break
        return {**counts, "store_id": identity, "seq": seq, "chain_hash": chain}
    finally:
        if owned:
            desk.close()
