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

from memory import ids  # the one Desk/Memory id codec

STAMP = re.compile(r"\[desk:(DR-\d{8}-\d{3,})\]")
MENTION = re.compile(r"\[ap:[A-Z0-9]{4,8}\]|(?:CLM|DR)-\d{8}-\d{3,}|"
                     r"Manager-Session-\d{3,4}(?:-[a-z])?")
RELATIONS = frozenset(("quotes", "relays", "rests_on", "copy_of", "supersedes",
                       "answers", "confirms", "overrules", "replies_to", "child_of",
                       "mentions", "owns", "for_item", "see_also", "appears_in", "about",
                       "annotates", "note_summary", "summarizes", "reply_context"))
HOW_VALUES = frozenset(("mechanical", "explicit", "declared", "verified"))


def cut_stamps(text: str, doc_key: str, level: int | None = None) -> tuple[str, list[dict]]:
    """Cut each stamped span, or the rest of its paragraph if its close is absent; an id that is not a real
    ruling is left in the text and makes no edge."""
    result, edges, pos = [], [], 0
    while match := STAMP.search(text, pos):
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
    result = []
    for target in dict.fromkeys(m.group() for m in MENTION.finditer(text)):
        if target.startswith(("CLM-", "DR-")):
            try:
                target = ids.parse_id(target).canonical
            except ValueError:
                continue
        dst = ("program:" + target if target.startswith("[ap:") else
               "claim:" + target if target.startswith("CLM-") else
               "ruling:" + target if target.startswith("DR-") else "session:" + target)
        result.append({"src": src, "rel": "mentions", "dst": dst,
                       "src_level": level, "how": "mechanical", "ts": ts})
    return result


def fate_edges(text: str, src: str, level: int = 1, ts=None) -> list[dict]:
    result = []
    for match in re.finditer(r"(?:CLM|DR)-\d{8}-\d{3,}", text):
        try:
            found = ids.parse_id(match.group())
        except ValueError:
            continue
        prefix = re.split(r"\n[ \t]*\n", text[:match.start()])[-1]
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
        rows = db.execute("""SELECT c.chunk_id,c.seq,c.level,d.key FROM chunks c JOIN docs d USING(doc_id)
            WHERE c.norm_sha=? AND c.retrievable=1 ORDER BY c.level,d.event_ts,d.key,c.seq""", (sha,)).fetchall()
        if not rows:
            continue
        canonical = f"{rows[0]['key']}¶{rows[0]['seq']}"
        for row in rows:
            ref = f"{row['key']}¶{row['seq']}"
            db.execute("DELETE FROM edges WHERE src=? AND rel='copy_of'", (ref,))
            db.execute("UPDATE chunks SET canonical_ref=? WHERE chunk_id=?",
                       (canonical if len(rows) > 1 else None, row["chunk_id"]))
            if ref != canonical:
                written.append({"src": ref, "rel": "copy_of", "dst": canonical,
                                "src_level": row["level"], "dst_level": rows[0]["level"],
                                "how": "mechanical"})
    add_edges(db, written)
    return written
