"""Mechanical edges shared by all six source readers.

cut_stamps(text, doc_key, level=None) -> (clean_text, edge_dicts).
mentions(text, src, level=None, ts=None), fate_edges(...) -> edge_dicts.
copy_of(index, doc_key=None) canonicalizes equal normalized chunks and returns
the edges it wrote. It chooses the lowest level, then earliest event and ref.
replies_to(doc_key, target, how="mechanical") -> one edge or an empty list.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import anchor_ids  # the one AP-handle codec
import manager_session_ids  # the one Manager-Session codec
from memory import ids  # the one Desk/Memory id codec

# Only the bracket label is this module's own grammar: the identity inside it is the codec's, validated below.
_STAMP_OPEN = re.compile(r"\[desk:([^\]]+)\]")
RELATIONS = frozenset(("quotes", "relays", "rests_on", "copy_of", "supersedes",
                       "answers", "confirms", "overrules", "replies_to", "child_of",
                       "mentions", "owns", "for_item", "see_also", "appears_in", "about",
                       "annotates", "note_summary", "summarizes", "reply_context"))
HOW_VALUES = frozenset(("mechanical", "explicit", "declared", "verified"))


def cut_stamps(text: str, doc_key: str, level: int | None = None) -> tuple[str, list[dict]]:
    """Cut each stamped span, or the rest of its paragraph if its close is absent; an id that is not a real
    ruling is left in the text and makes no edge."""
    result, edges, pos = [], [], 0
    while match := _STAMP_OPEN.search(text, pos):
        try:
            ruling = ids.parse_id(match.group(1), expected_kind="DR")
        except ValueError:
            result.append(text[pos:match.end()])   # not a stamp: keep the text exactly as it came
            pos = match.end()
            continue
        result.append(text[pos:match.start()])
        close = "[/desk:" + ruling.canonical + "]"
        end = text.find(close, match.end())
        if end >= 0:
            pos = end + len(close)
        else:
            paragraph_end = re.search(r"\n[ \t]*\n", text[match.end():])
            pos = match.end() + paragraph_end.start() if paragraph_end else len(text)
        edges.append({"src": "ruling:" + ruling.canonical, "rel": "appears_in",
                      "dst": doc_key, "src_level": 5, "dst_level": level, "how": "mechanical"})
    result.append(text[pos:])
    return "".join(result), edges


def mentions(text: str, src: str, level: int | None = None, ts=None) -> list[dict]:
    """Every cited AP, Desk/Memory id and Manager-Session mention, each through its one codec.

    The codecs own the token boundary, so ``DR-20261211-1000abc`` is no id at all rather than a truncated one."""
    targets: list[str] = ["program:" + citation for citation in anchor_ids.find_ap_citations(text)]
    targets += [("claim:" if found.kind == "CLM" else "ruling:") + found.canonical
                for found in ids.find_ids(text) if found.kind in ("CLM", "DR")]
    targets += ["session:" + stamp for stamp in manager_session_ids.find_manager_sessions(text)]
    return [{"src": src, "rel": "mentions", "dst": target,
             "src_level": level, "how": "mechanical", "ts": ts}
            for target in dict.fromkeys(targets)]


def fate_edges(text: str, src: str, level: int = 1, ts=None) -> list[dict]:
    """Desk/Memory fate edges from the one id scanner, located by its canonical spelling for the verb prefix."""
    result, cursor = [], 0
    for found in ids.find_ids(text):
        if found.kind not in ("CLM", "DR"):
            continue
        start = text.find(found.canonical, cursor)
        if start < 0:
            continue
        cursor = start + len(found.canonical)
        prefix = re.split(r"\n[ \t]*\n", text[:start])[-1]
        rel = ("overrules" if re.search(r"\boverrule(?:s|d)?\b", prefix, re.I) else
               "confirms" if re.search(r"\bconfirm(?:s|ed)?\b", prefix, re.I) else "answers")
        target = ("claim:" if found.kind == "CLM" else "ruling:") + found.canonical
        result.append({"src": src, "rel": rel, "dst": target, "src_level": level,
                       "dst_level": 4 if target.startswith("claim:") else 5,
                       "how": "mechanical", "ts": ts})
    return result


def replies_to(doc_key: str, target: str | None, *, how: str = "mechanical") -> list[dict]:
    """An explicit named Reply source, or merely the message before his."""
    return [{"src": doc_key, "rel": "replies_to", "dst": target, "src_level": 1,
             "how": how}] if target else []


def relation_label(rel: str, how: str) -> str:
    """Navigation wording is not an assertion that adjacency means an answer."""
    if rel == "replies_to":
        return "reply to the named message" if how == "explicit" else "the message before his"
    return rel


def copy_of(db, doc_key: str | None = None) -> list[dict]:
    """Rebuild copy edges for affected normalized hashes, including old canonicals."""
    if doc_key is None:
        hashes = [r[0] for r in db.execute("SELECT DISTINCT norm_sha FROM chunks WHERE retrievable=1")]
    else:
        hashes = [r[0] for r in db.execute("""SELECT DISTINCT c.norm_sha FROM chunks c
            JOIN docs d USING(doc_id) WHERE d.key=? AND c.retrievable=1""", (doc_key,))]
    written = []
    from memory.store import add_edges
    for sha in hashes:
        rows = db.execute("""SELECT c.chunk_id,c.doc_id,c.seq,c.level,d.key FROM chunks c JOIN docs d USING(doc_id)
            WHERE c.norm_sha=? AND c.retrievable=1 ORDER BY c.level,d.event_ts,d.key,c.seq""", (sha,)).fetchall()
        if not rows:
            continue
        canonical = f"{rows[0]['key']}¶{rows[0]['seq']}"
        target = (rows[0]["doc_id"], rows[0]["seq"]) if len(rows) > 1 else (None, None)
        for row in rows:
            ref = f"{row['key']}¶{row['seq']}"
            db.execute("DELETE FROM edges WHERE src=? AND rel='copy_of'", (ref,))
            db.execute("""UPDATE chunks SET canonical_doc_id=?,canonical_chunk_index=?
                          WHERE chunk_id=?""", (*target, row["chunk_id"]))
            if ref != canonical:
                written.append({"src": ref, "rel": "copy_of", "dst": canonical,
                                "src_level": row["level"], "dst_level": rows[0]["level"],
                                "how": "mechanical"})
    add_edges(db, written)
    return written
