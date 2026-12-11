"""The Manager's text replies, indexed at L3 through the existing conversation reader.

History is read only. The independent archived-at watermark covers every
Manager conversation, not just files changed in nexus-data. No tools or tool
previews are ever passed to the chunker.
"""
from __future__ import annotations

import json
import time

from memory import chunking, edges, manager_turns, retention, store


# @beacon[
#   id=opc-memory@assistant_document,
#   slice_labels=opc-memory-time,
#   kind=ast,
#   comment=Builds the Manager's current L3 assistant prose at its native message timestamp with separate authorship and source identity; no tool-only text becomes a record.,
# ]
def document(conversation, entry):
    context = f"The Manager, not Dan · {entry.session} · message {entry.ref}"
    chunks = [{"seq": 0, "text": context, "class": "context", "retrievable": 0}]
    chunks += [{"seq": n, **chunk} for n, chunk in enumerate(chunking.paragraphs(entry.text), 1)]
    linked = []
    for chunk in chunks[1:]:
        linked += edges.mentions(chunk["text"], f"{entry.ref}¶{chunk['seq']}", 3, entry.ts)
    meta = {"history_key": conversation.key, "turn_seq": entry.seq, "turn_id": entry.ref.rsplit("#", 1)[1]}
    fingerprint = json.dumps({"chunks": chunks, "ts": entry.ts, "session": entry.session},
                             ensure_ascii=False, sort_keys=True)
    return {"key": entry.ref, "level": 3, "kind": "assistant-turn", "author": "manager",
            "title": "The Manager's reply · message " + meta["turn_id"], "session": entry.session,
            "event_ts": entry.ts, "meta_json": meta, "content_sha": store.digest(fingerprint),
            "page_sha": store.digest("\n\n".join(c["text"] for c in chunks)),
            "chunks": chunks, "edges": linked}


# @beacon[
#   id=opc-memory@history_assistant_ingest,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Ingests every in-window Manager assistant message's prose at L3 through manager_turns with its own History watermark; expired turns are skipped at admission, native message refs remain distinct and tool-only rows add nothing.,
# ]
def ingest(args, cfg, *, conversations=None, read=None, archive_path=None):
    db = args.store
    now = int(getattr(args, "now_ms", None) or time.time() * 1000)
    after = 0 if getattr(args, "full", False) else int(
        (store.get_watermark(db, "l3_history") or {}).get("cursor_int") or 0)
    if conversations is None:
        conversations, _ = manager_turns.conversations(archive_path=archive_path, after=after, live=False)
    read = read or (lambda conv: manager_turns.turns(conv, archive_path=archive_path))
    counts = {"sessions": 0, "messages": 0, "changed": 0, "chunks": 0, "deleted": 0}
    watermark = after
    for conv in conversations:
        reduced = read(conv)
        expected = set()
        counts["sessions"] += 1
        for entry in manager_turns.entries(conv, reduced, join_assistant=False):
            if entry.who != "manager":
                continue
            if retention.is_expired(3, entry.ts, None, now, cfg, admission=True):
                counts["expired_skipped"] = counts.get("expired_skipped", 0) + 1
                continue
            built = document(conv, entry)
            expected.add(built["key"])
            counts["messages"] += 1
            counts["chunks"] += len(built["chunks"]) - 1
            counts["changed"] += db.upsert_doc(built, built["chunks"], built["edges"])
        prefix = f"h:{conv.key}#"
        for old in db.execute("SELECT key FROM docs WHERE kind='assistant-turn' AND substr(key,1,?)=?",
                              (len(prefix), prefix)).fetchall():
            if old[0] not in expected:
                store.delete_doc(db, old[0])
                counts["deleted"] += 1
        watermark = max(watermark, conv.archived_at)
        db.commit()
    store.set_watermark(db, "l3_history", cursor_int=watermark, last_counts_json=json.dumps(counts))
    db.commit()
    return counts
