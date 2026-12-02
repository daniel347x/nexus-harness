"""The quotation check (spec rev 1 §2.3): Dan's exact words, never an agent's.

Both sides are normalized the same way, the quotation is cut into pieces at every ellipsis, and the
check passes only when every piece occurs, in order, in one turn of Dan's. ``find`` locates the
newest level-1 turn that holds the words; its candidates come from an FTS5 phrase query on the
longest piece over ``fts_l1``. Every paragraph touched by every piece must have an allowed class;
a pasted block is reported as not found with a lead, never as a pass.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
import json
import sqlite3
import sys
import unicodedata
from pathlib import Path
from typing import Any, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# A quotation piece needs four words: "a shorter piece makes the whole quotation fail with lead = None".
MIN_WORDS = 4
# "first 50" candidate turns, newest passing turn wins.
CANDIDATE_LIMIT = 50
CANDIDATE_ROWS = 50

_CHAR_MAP = str.maketrans({
    "\u201c": '"', "\u201d": '"',
    "\u2018": "'", "\u2019": "'",
    "\u00ab": '"', "\u00bb": '"',
    "\u2012": "-", "\u2013": "-", "\u2014": "-", "\u2212": "-",
})
_ELLIPSIS_SPLIT = re.compile(r"\[\.\.\.\]|\.{3}")
_BLOCKQUOTE = re.compile(r"^\s*(?:>\s?)+")
_LIST_MARKER = re.compile(r"^\s*(?:[-+*•]|\d+[.)])\s+")
_OPEN_UNDERSCORE = re.compile(r"(?<![\w])_+")
_CLOSE_UNDERSCORE = re.compile(r"_+(?![\w])")
_EDGE_STARS = re.compile(r"(?<!\w)\*+|\*+(?!\w)")
_WHITESPACE = re.compile(r"\s+")
_PHRASE_WORD = re.compile(r"[\w']+")


def normalize(text: str) -> str:
    """The one normalization both the quotation and its source go through (§2.3 step 1)."""
    if not text:
        return ""
    text = unicodedata.normalize("NFKC", str(text))
    text = text.translate(_CHAR_MAP).replace("\u2026", "...")
    lines = []
    for line in text.splitlines():
        line = _BLOCKQUOTE.sub("", line)
        line = _LIST_MARKER.sub("", line)
        lines.append(line)
    text = "\n".join(lines)
    text = text.replace("`", "").replace("~~", "")
    text = _EDGE_STARS.sub("", text)
    text = _OPEN_UNDERSCORE.sub("", text)
    text = _CLOSE_UNDERSCORE.sub("", text)
    text = _WHITESPACE.sub(" ", text)
    return text.casefold().strip()


def pieces(quote: str) -> list[str]:
    """Split a normalized quotation at ``...``, ``[...]`` and ``[…]``; drop empty pieces."""
    text = normalize(quote)
    if not text:
        return []
    return [part.strip() for part in _ELLIPSIS_SPLIT.split(text) if part.strip()]


def _usable(parts: Sequence[str]) -> bool:
    """Every piece at least MIN_WORDS words; an empty quotation is never usable."""
    return bool(parts) and all(len(part.split()) >= MIN_WORDS for part in parts)


def _in_order(parts: Sequence[str], haystack: str) -> bool:
    pos = 0
    for part in parts:
        found = haystack.find(part, pos)
        if found < 0:
            return False
        pos = found + len(part)
    return True


def _check_parts(parts: Sequence[str], source_text: str) -> bool:
    if not source_text:
        return False
    return _in_order(parts, normalize(source_text))


# @beacon[
#   id=memory-quote@check,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=The pure text exactness test: every normalized piece must occur in order and have four words; a near match never passes, while find adds the mandatory paragraph-class checks when metadata is available.,
# ]
def check(quote: str, source_text: str) -> bool:
    """Check exact text and order; ``find`` additionally checks paragraph classes."""
    parts = pieces(quote)
    if not _usable(parts) or not source_text:
        return False
    return _check_parts(parts, source_text)


@dataclass
class QuoteResult:
    """What ``find`` learned: the passing turn, or the nearest lead, never a pass."""
    found: bool
    ref: str | None = None          # the L1 chunk ref whose turn holds every piece
    doc: str | None = None          # its document key
    turn_ts: int | None = None      # the turn's time: the date every citation uses
    session: str | None = None      # "Manager-Session-350"
    class_: str | None = None       # the class of the paragraph holding the first piece
    lead: str | None = None         # with found False: the nearest candidate, for a human

    def to_dict(self) -> dict[str, Any]:
        """The wire shape ``oc.sh mem verify --json`` prints."""
        return {"found": self.found, "ref": self.ref, "doc": self.doc, "turn_ts": self.turn_ts,
                "session": self.session, "class": self.class_, "lead": self.lead}


_CANDIDATE_SQL = """SELECT d.doc_id, d.key AS doc_key, d.level, d.event_ts, d.session, d.meta_json, c.seq
                   FROM fts_l1 JOIN chunks c ON c.chunk_id = fts_l1.rowid
                   JOIN docs d ON d.doc_id = c.doc_id
                   WHERE fts_l1 MATCH ? AND d.level = 1"""

_TURN_SQL = """SELECT seq, class, text FROM chunks
              WHERE doc_id = ? AND class <> 'context' ORDER BY seq"""

_DOC_SQL = "SELECT doc_id, key, level, event_ts, session, meta_json FROM docs WHERE key = ?"


def _ref_of(key: str, seq: int) -> str:
    return f"{key}¶{seq}"


def _split_ref(ref: str) -> tuple[str, int | None]:
    key, sep, seq = ref.rpartition("¶")
    if sep and seq.isdigit():
        return key, int(seq)
    return ref, None


def _fts_phrase(part: str) -> str | None:
    tokens = _PHRASE_WORD.findall(part)
    if not tokens:
        return None
    return '"' + " ".join(tokens) + '"'


def _candidates(store, parts: Sequence[str], *, session: str | None = None,
                exclude_session: str | None = None) -> list[dict]:
    """Up to CANDIDATE_LIMIT turns from an FTS5 phrase query on the longest piece, best first."""
    phrase = _fts_phrase(max(parts, key=len))
    if not phrase:
        return []
    sql = _CANDIDATE_SQL
    args: list[Any] = [phrase]
    if session is not None:
        sql += " AND d.session = ?"
        args.append(session)
    if exclude_session is not None:
        sql += " AND (d.session IS NULL OR d.session <> ?)"
        args.append(exclude_session)
    sql += " ORDER BY bm25(fts_l1) LIMIT ?"
    args.append(CANDIDATE_ROWS)
    seen: set[int] = set()
    picked: list[dict] = []
    for row in store.execute(sql, args).fetchall():
        if row["doc_id"] in seen:
            continue
        seen.add(row["doc_id"])
        picked.append({"doc_id": row["doc_id"], "key": row["doc_key"], "event_ts": row["event_ts"],
                       "session": row["session"], "seq": row["seq"], "meta_json": row["meta_json"]})
        if len(picked) >= CANDIDATE_LIMIT:
            break
    return picked


def _turn(store, doc_id: int) -> list[sqlite3.Row]:
    return store.execute(_TURN_SQL, (doc_id,)).fetchall()


def _locate(turn: Sequence[sqlite3.Row], parts: Sequence[str], key: str,
            allowed: tuple[str, ...]) -> tuple[tuple | None, tuple | None, bool]:
    """Match every piece in order, allowing only spans whose paragraphs may verify.

    Return the first piece's location, an offending paragraph when one was seen,
    and whether every piece passed. A piece crossing a class boundary checks all
    paragraphs it touches. An earlier pasted copy does not hide a later original.
    """
    normalized = [(row, normalize(row["text"])) for row in turn]
    normalized = [(row, text) for row, text in normalized if text]
    joined = " ".join(text for row, text in normalized)
    ranges, start = [], 0
    for row, norm in normalized:
        ranges.append((start, start + len(norm), row))
        start += len(norm) + 1
    first, blocked, cursor = None, None, 0
    for number, part in enumerate(parts):
        pos = joined.find(part, cursor)
        matched = False
        while pos >= 0:
            covered = [row for lo, hi, row in ranges if lo < pos + len(part) and hi > pos]
            if covered:
                location = (covered[0], _ref_of(key, covered[0]["seq"]))
                if number == 0 and first is None:
                    first = location
                bad = next((row for row in covered if row["class"] not in allowed), None)
                if bad is None:
                    if number == 0:
                        first = location
                    cursor = pos + len(part)
                    matched = True
                    break
                if blocked is None:
                    blocked = (bad, _ref_of(key, bad["seq"]))
            pos = joined.find(part, pos + 1)
        if not matched:
            return first, blocked, False
    return first, None, True


def _scan(store, parts: Sequence[str], candidates: Sequence[dict],
          allowed: tuple[str, ...]) -> QuoteResult:
    """Check every piece's paragraph classes; the newest wholly allowed turn wins."""
    nearest: str | None = None
    disallowed: tuple[str, str] | None = None
    best: QuoteResult | None = None
    for cand in candidates:
        if nearest is None:
            nearest = _ref_of(cand["key"], cand["seq"])
        turn = _turn(store, cand["doc_id"])
        if not turn:
            continue
        located, blocked, passed = _locate(turn, parts, cand["key"], allowed)
        if not passed or located is None:
            if blocked is not None and disallowed is None:
                first_class = located[0]["class"] if located else blocked[0]["class"]
                disallowed = (blocked[1], first_class)
            continue
        row, ref = located
        ts = cand["event_ts"] or 0
        if best is None or ts > (best.turn_ts or 0):
            best = QuoteResult(True, ref=ref, doc=cand["key"], turn_ts=(
                None if json.loads(cand.get("meta_json") or "{}").get("date_unknown") else cand["event_ts"]),
                               session=cand["session"], class_=row["class"])
    if best is not None:
        return best
    if disallowed is not None:
        return QuoteResult(False, lead=disallowed[0], class_=disallowed[1])
    return QuoteResult(False, lead=nearest)


def _find_in_ref(store, parts: Sequence[str], source_ref: str,
                 allowed: tuple[str, ...]) -> QuoteResult:
    """Test one named turn: every paragraph of its document, joined (§2.3 step 4)."""
    key, _seq = _split_ref(source_ref)
    doc = store.execute(_DOC_SQL, (key,)).fetchone()
    if doc is None and key != source_ref:
        doc = store.execute(_DOC_SQL, (source_ref,)).fetchone()
    if doc is None:
        return QuoteResult(False, lead=source_ref)
    if int(doc["level"]) != 1:
        return QuoteResult(False, lead=source_ref, doc=doc["key"], turn_ts=doc["event_ts"],
                           session=doc["session"])
    turn = _turn(store, doc["doc_id"])
    if not turn:
        return QuoteResult(False, lead=source_ref, doc=doc["key"], turn_ts=doc["event_ts"],
                           session=doc["session"])
    located, blocked, passed = _locate(turn, parts, doc["key"], allowed)
    if not passed or located is None:
        return QuoteResult(False, lead=blocked[1] if blocked else source_ref, doc=doc["key"],
                           turn_ts=doc["event_ts"], session=doc["session"],
                           class_=located[0]["class"] if located else None)
    row, ref = located
    return QuoteResult(True, ref=ref, doc=doc["key"], turn_ts=(
        None if json.loads(doc["meta_json"] or "{}").get("date_unknown") else doc["event_ts"]),
                       session=doc["session"], class_=row["class"])


# @beacon[
#   id=memory-quote@find,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Finds exact L1 words with every touched paragraph class checked; source refs scope a whole source and legacy notes retain an unknown quotation date instead of the epoch sentinel.,
# ]
def find(store, quote: str, *, source_ref: str | None = None, session: str | None = None,
         classes: tuple[str, ...] = ("said", "relayed")) -> QuoteResult:
    """Locate a verified quotation at level 1, checking every piece's paragraph classes.

    ``store`` is an opened index (``memory.store.open_index``): its connection, with ``docs``,
    ``chunks`` and ``fts_l1`` as the spec builds them.
    """
    parts = pieces(quote)
    if not _usable(parts):
        return QuoteResult(False)
    if not hasattr(store, "execute"):
        raise TypeError("quote.find(store, …) needs the opened index (memory.store.open_index), not the store module")
    allowed = tuple(cls for cls in classes if cls in ("said", "relayed"))
    if source_ref:
        return _find_in_ref(store, parts, source_ref, allowed)
    first = _scan(store, parts, _candidates(store, parts, session=session), allowed)
    if first.found or session is None:
        return first
    wider = _scan(store, parts, _candidates(store, parts, exclude_session=session), allowed)
    if wider.found:
        return wider
    return QuoteResult(False, lead=first.lead or wider.lead,
                       class_=first.class_ or wider.class_)
