"""Rechunk corrected L1 words with a verified migration of incoming references.

Quotation edges carry their exact span in metadata. Copies are recomputed from
normalized equality, never redirected by paragraph number. An unrecognized
dependency is reported rather than guessed; its old paragraphs remain under a
fingerprint that ignores the index's own row identities, so a later pass writes
nothing, as the Reply backfill contract allows.
"""
from __future__ import annotations

import json

from memory import formats, quote, store


class UnclearReference(Exception):
    pass


def _prefix_bounds(key):
    """The half-open text range covering one document's chunk refs, never its key alone."""
    return key + "¶", key + chr(ord("¶") + 1)


# @beacon[
#   id=opc-memory@quoted_span,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Reads exact edge quotation metadata and existing source quotes from the same index. For a verified ruling rests_on edge whose metadata is empty, decodes only that ruling's own load-bearing note chunks with the existing grill-note codec and selects the matching exact quotation through quote.find; never opens another store or source reader.,
# ]
def quoted_span(db, edge):
    """Resolve one indexed edge's exact span, including its own pre-fix ruling note representation."""
    meta = json.loads(edge.get("meta_json") or "{}")
    if meta.get("quote"):
        return meta["quote"]
    source = db.chunk_by_ref(edge["src"])
    if source:
        for item in source.get("meta", {}).get("quotes", []):
            if isinstance(item, dict) and item.get("ref") == edge["dst"] and item.get("text"):
                return item["text"]
        if (not meta and edge["src"].startswith("ruling:") and source["kind"] == "ruling"
                and edge["rel"] == "rests_on" and edge["how"] == "verified"):
            quotations = []
            for row in db.execute(
                    "SELECT text FROM chunks WHERE doc_id=? AND class='note' ORDER BY seq",
                    (source["doc_id"],)):
                try:
                    note = formats.parse_grill_note(row["text"])
                except formats.FormatError:
                    continue
                if (note.get("basis") == "quoted" and note.get("load_bearing")
                        and note.get("ref") == edge["dst"] and note.get("quote")):
                    quotations.append(note["quote"])
            if quotations:
                # The original edge may have verified a later note sharing the same ref.
                # If none survives, return its exact span for replace_doc to invalidate normally.
                key = edge["dst"].rsplit("¶", 1)[0]
                return next((text for text in quotations if quote.find(
                    db, text, source_ref=key, classes=("said",)).found), quotations[0])
    return None


def _reduce_verified_count(db, source_ref):
    source = db.chunk_by_ref(source_ref)
    if source is None:
        return
    meta = source["meta"]
    counts = meta.get("quotes")
    if isinstance(counts, dict) and "verified" in counts:
        counts["verified"] = max(0, int(counts["verified"]) - 1)
        encoded = store.json_text(meta)
        db.execute("UPDATE docs SET meta_json=?,content_sha=? WHERE key=?",
                   (encoded, store.digest(source["content_sha"] + encoded), source["doc_key"]))


# @beacon[
#   id=opc-memory@remove_false_l1_source,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Removes a newly recognized agent source from L1 through indexed incoming-edge ranges and revokes false quotation and copy authority; note rebuilds can also revoke and report every remaining unmappable reference.,
# ]
def remove_doc(db, key, *, report_revoked=False):
    """Revoke false L1 authority using indexed edge ranges; notes also report unmappable references."""
    counts = {"invalidated": 0, "copies_rebuilt": 0}
    if report_revoked:
        counts["revoked"] = []
    prefix, upper = _prefix_bounds(key)
    incoming = [dict(row) for row in db.execute(
        "SELECT * FROM edges WHERE dst=? OR (dst>=? AND dst<?)", (key, prefix, upper))]
    for edge in incoming:
        authority = edge["rel"] == "copy_of" or (
                edge["rel"] in ("quotes", "relays", "rests_on") and edge["how"] == "verified")
        if authority or report_revoked:
            db.execute("DELETE FROM edges WHERE src=? AND rel=? AND dst=?",
                       (edge["src"], edge["rel"], edge["dst"]))
            if edge["rel"] == "copy_of":
                counts["copies_rebuilt"] += 1
            elif authority:
                counts["invalidated"] += 1
                _reduce_verified_count(db, edge["src"])
            if report_revoked:
                counts["revoked"].append({"source": edge["src"], "destination": edge["dst"],
                    "relation": edge["rel"], "why": "The note no longer has confirmed level 1 words."})
    row = db.execute("SELECT doc_id FROM docs WHERE key=?", (key,)).fetchone()
    if row:
        db.execute("""UPDATE chunks SET canonical_doc_id=NULL, canonical_chunk_index=NULL
                      WHERE canonical_doc_id=?""", (row["doc_id"],))
    store.delete_doc(db, key)
    return counts


# @beacon[
#   id=opc-memory@replace_l1_references,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Replaces corrected L1 chunks using indexed edge ranges and rechecks exact quotations and references. Persists recovered ruling quotes on their remapped edges so later corrections need no legacy note decode. History retains unclear old paragraphs with database-owned chunk identities removed before hashing and upsert, so a second pass writes nothing; strict note rebuilds revoke unmappable edges instead.,
# ]
def replace_doc(db, doc, *, retain_unclear=True):
    """Rebuild L1 with indexed exact edge migration and stable pending chunks; strict notes revoke."""
    key = doc["key"]
    old = [dict(row) for row in db.execute("""SELECT c.* FROM chunks c JOIN docs d USING(doc_id)
        WHERE d.key=? ORDER BY c.seq""", (key,))]
    counts = {"remapped": 0, "reverified": 0, "invalidated": 0, "copies_rebuilt": 0, "pending": []}
    if not retain_unclear:
        counts["revoked"] = []
    if not old:
        return db.upsert_doc(doc, doc["chunks"], doc["edges"]), counts
    prefix, upper = _prefix_bounds(key)
    incoming_sql, incoming_params = "SELECT * FROM edges WHERE dst>=? AND dst<?", (prefix, upper)
    if not retain_unclear:
        incoming_sql += " OR dst=?"
        incoming_params = (*incoming_params, key)
    incoming = [dict(row) for row in db.execute(incoming_sql, incoming_params)]
    old_outgoing = [dict(row) for row in db.execute(
        "SELECT * FROM edges WHERE src>=? AND src<?", (prefix, upper))]
    old_by_ref = {f"{key}¶{c['seq']}": c for c in old}
    new_by_norm = {}
    for chunk in doc["chunks"]:
        new_by_norm.setdefault(quote.normalize(chunk["text"]), []).append(chunk)
    exact_map = {}
    for ref, chunk in old_by_ref.items():
        matching = new_by_norm.get(quote.normalize(chunk["text"]), [])
        if matching:
            match = next((c for c in matching if c["seq"] == chunk["seq"]), matching[0])
            exact_map[ref] = f"{key}¶{match['seq']}"
    old_doc_id = old[0]["doc_id"]
    db.execute("SAVEPOINT l1_reference_migration")
    try:
        changed = db.upsert_doc(doc, doc["chunks"], doc["edges"])
        if not changed:
            db.execute("RELEASE l1_reference_migration")
            return False, counts
        for edge in incoming:
            # Edges sourced inside this same turn are rebuilt by its reader.
            if edge["src"] == key or edge["src"].startswith(key + "¶"):
                continue
            db.execute("DELETE FROM edges WHERE src=? AND rel=? AND dst=?",
                       (edge["src"], edge["rel"], edge["dst"]))
            if edge["rel"] == "copy_of":
                counts["copies_rebuilt"] += 1
                continue
            if edge["rel"] in ("quotes", "relays", "rests_on") and edge["how"] == "verified":
                span = quoted_span(db, edge)
                if not span:
                    if retain_unclear:
                        raise UnclearReference(f"{edge['rel']} from {edge['src']} has no exact quoted span")
                    counts["invalidated"] += 1
                    _reduce_verified_count(db, edge["src"])
                    counts["revoked"].append({"source": edge["src"], "destination": edge["dst"],
                        "relation": edge["rel"], "why": "The incoming edge has no exact quoted span."})
                    continue
                found = quote.find(db, span, source_ref=key, classes=("said",))
                counts["reverified"] += 1
                if not found.found:
                    counts["invalidated"] += 1
                    _reduce_verified_count(db, edge["src"])
                    if not retain_unclear:
                        counts["revoked"].append({"source": edge["src"], "destination": edge["dst"],
                            "relation": edge["rel"], "why": "The quotation is not in the confirmed own words."})
                    continue
                target = found.ref
                edge["ts"] = found.turn_ts
                if edge["src"].startswith("ruling:") and not json.loads(edge.get("meta_json") or "{}"):
                    edge["meta_json"] = store.json_text({"quote": span})
            else:
                target = key if edge["dst"] == key else exact_map.get(edge["dst"])
                if not target:
                    if retain_unclear:
                        raise UnclearReference(f"{edge['rel']} from {edge['src']} has no exact surviving target")
                    counts["revoked"].append({"source": edge["src"], "destination": edge["dst"],
                        "relation": edge["rel"], "why": "The incoming edge has no exact surviving target."})
                    continue
            counts["remapped"] += target != edge["dst"]
            edge["dst"] = target
            store.add_edges(db, [edge])
        rebuilt = db.execute("SELECT doc_id FROM docs WHERE key=?", (key,)).fetchone()
        db.execute("""UPDATE chunks SET canonical_doc_id=NULL, canonical_chunk_index=NULL
                      WHERE canonical_doc_id IN (?,?)""",
                   (old_doc_id, rebuilt["doc_id"] if rebuilt else old_doc_id))
        db.execute("RELEASE l1_reference_migration")
        return changed, counts
    except UnclearReference as error:
        db.execute("ROLLBACK TO l1_reference_migration")
        db.execute("RELEASE l1_reference_migration")
        counts = {k: 0 for k in ("remapped", "reverified", "invalidated", "copies_rebuilt")}
        counts["pending"] = [{"ref": key, "reason": str(error)}]
        # Context and direct source edges can still be corrected without renumbering.
        ephemeral = ("chunk_id", "doc_id", "canonical_doc_id", "canonical_chunk_index")
        safe = {**doc, "chunks": [
            {name: value for name, value in chunk.items() if name not in ephemeral}
            for chunk in [*doc["chunks"][:2], *(c for c in old if c["class"] != "context")]]}
        safe["meta_json"] = {**doc["meta_json"], "reply_migration_pending": str(error)}
        safe["edges"] = [*(e for e in doc["edges"] if not e["src"].startswith(key + "¶")), *old_outgoing]
        safe["content_sha"] = store.digest(store.json_text({"chunks": safe["chunks"], "meta": safe["meta_json"]}))
        safe["page_sha"] = store.digest("\n\n".join(c["text"] for c in safe["chunks"]))
        return db.upsert_doc(safe, safe["chunks"], safe["edges"]), counts
    except BaseException:
        db.execute("ROLLBACK TO l1_reference_migration")
        db.execute("RELEASE l1_reference_migration")
        raise
