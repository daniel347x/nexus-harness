"""One labelled search pipeline for humans, the Desk, and the claim writer.

search(index, Query(...), cfg=None) returns Answer. Query can also be a dict.
Answer is a dict with query, levels (string keys), bar and footer. The vector
source contract is in vectors.py; no caller has to change this file for piece B.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
import json
import re
import sys
import time
import unicodedata
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from memory import edges, labels, vectors
from memory.quote import normalize
from memory.store import (JOINED, chunk_by_doc_seq, chunk_by_ref, get_all_watermarks,
                          get_manifest, row_dict)

NY = ZoneInfo("America/New_York")
STOPWORDS = set("""a about above after again against all am an and any are aren't as at be because
been before being below between both but by can cannot could couldn't did didn't do does doesn't
doing don't down during each few for from further had hadn't has hasn't have haven't having he
he'd he'll he's her here here's hers herself him himself his how how's i i'd i'll i'm i've if in
into is isn't it it's its itself just let's me more most must mustn't my myself no nor not of off
on once only or other ought our ours ourselves out over own same shall shan't she she'd she'll
she's should shouldn't so some such than that that's the their theirs them themselves then there
there's these they they'd they'll they're they've this those through to too under until up very
was wasn't we we'd we'll we're we've were weren't what what's when when's where where's which
while who who's whom why why's with won't would wouldn't you you'd you'll you're you've your yours
yourself yourselves get got also now please need want like may might make way thing things
""".split())
IDENTIFIER = re.compile(r"\[ap:[A-Z0-9]{4,8}\]|(?:CLM|DR)-\d{8}-\d{3}|"
                         r"Manager-Session-\d{3,4}(?:-[a-z])?|cc-[0-9a-f-]{8,}|ses_\w+", re.I)
QUOTED = re.compile(r'"([^"]+)"|“([^”]+)”')


@dataclass
class Query:
    """Current-source selection; event dates never select earlier indexed versions."""

    question: str
    also: list[str] = field(default_factory=list)
    exact: list[str] = field(default_factory=list)
    levels: list[int] | None = None
    for_: str = "any"
    bar: list[int] | None = None
    program: str | None = None
    session: str | None = None
    event_since: str | int | None = None
    history: bool = False
    top: int | None = None
    no_vectors: bool = False
    live: bool | None = None
    now_ms: int | None = None


class Answer(dict):
    """The locked JSON envelope, also available by attribute for in-process callers."""

    def __getattr__(self, key):
        try:
            return self[key]
        except KeyError:
            raise AttributeError(key) from None


def phrase(text: str) -> str:
    # Phrase tokens mirror unicode61: punctuation, hyphens and underscores split.
    tokens = re.findall(r"[^\W_]+", text.casefold(), re.UNICODE)
    return '"' + " ".join(tokens) + '"' if tokens else ""


def keyword_query(text: str, exact=()) -> str:
    """FTS syntax is data: identifiers/quoted spans are phrases, words are quoted."""
    terms = []
    def take_identifier(match):
        terms.append(phrase(match.group()))
        return " "
    remaining = IDENTIFIER.sub(take_identifier, text)
    def take_quote(match):
        terms.append(phrase(match.group(1) or match.group(2)))
        return " "
    remaining = QUOTED.sub(take_quote, remaining)
    for word in re.findall(r"[\w']+", remaining.casefold()):
        if len(word) >= 2 and word not in STOPWORDS:
            terms.append('"' + word.replace('"', '""') + '"')
    terms = list(dict.fromkeys(t for t in terms if t))
    base = "(" + " OR ".join(terms) + ")" if terms else ""
    exacts = [phrase(s) for s in exact if phrase(s)]
    return " AND ".join(([base] if base else []) + exacts)


def live_keyword_score(text: str, phrasings: list[str], exact=()) -> float:
    """The same phrase/word grammar on transient turns, without touching SQLite."""
    def tokens(value):
        folded = "".join(c for c in unicodedata.normalize("NFKD", value.casefold())
                         if not unicodedata.combining(c))
        return re.findall(r"[^\W_]+", folded)
    body = tokens(text)
    def contains(value):
        wanted = tokens(value)
        return bool(wanted) and any(body[i:i + len(wanted)] == wanted for i in range(
            len(body) - len(wanted) + 1))
    if any(not contains(value) for value in exact):
        return 0
    best = 0.0
    for phrasing in phrasings:
        terms = re.findall(r'"([^"]+)"', keyword_query(phrasing))
        if terms:
            best = max(best, sum(contains(term) for term in terms) / len(terms))
    return best


def date_bound(value, now_ms: int) -> int | None:
    """Parse a search lower bound, ingest cutoff or validity instant as epoch milliseconds."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return int(value)
    relative = re.fullmatch(r"(\d+(?:\.\d+)?)([dhw])", value)
    if relative:
        return now_ms - int(float(relative[1]) * {"d": 86400000, "h": 3600000, "w": 604800000}[relative[2]])
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=NY)
    return int(parsed.timestamp() * 1000)


def program_bar(cfg, program) -> list[int]:
    """Decide bars are stored in the engine Desk store; a missing store raises instead of guessing."""
    from engine.desk.store import Desk
    with Desk.reader(cfg.get("engine_store_path") if isinstance(cfg, dict) else None) as desk:
        modes = desk.get_modes()
    selected = (modes.get("programs") or {}).get(program, modes.get("default") or {})
    return list(selected.get("bar", [1, 2]))


def query_levels(query: Query, cfg) -> tuple[list[int], list[int] | None]:
    bar = query.bar if query.bar is not None else program_bar(cfg, query.program) if query.for_ == "decide" else None
    levels = query.levels
    if levels is None:
        levels = (sorted(set((bar or [1, 2]) + [4])) if query.for_ == "decide" else
                  [1, 2, 3, 4, 6] if query.for_ == "card" else [5] if query.for_ == "precedent" else
                  list(range(1, 7)))
    return sorted(set(levels)), bar


def is_stale(hit: dict, now_ms: int) -> bool:
    holds = hit.get("meta", {}).get("holds_until")
    return bool(holds and date_bound(holds, now_ms) < now_ms)


def passes(hit: dict, query: Query, cfg, now_ms: int) -> bool:
    """Admit current-source hits by an optional event lower bound and the existing filters."""
    level, ts = hit["level"], hit["event_ts"]
    since = date_bound(query.event_since, now_ms)
    if not hit.get("meta", {}).get("date_unknown") and since is not None and ts < since:
        return False
    if query.program and level in (3, 5) and hit.get("program") != query.program:
        return False
    if query.session and (level in (1, 2) or hit.get("kind") in (
            "assistant-turn", "reply-context", "note-summary")):
        wanted = query.session if query.session.startswith("Manager-Session-") else "Manager-Session-" + query.session
        if hit.get("session") != wanted:
            return False
    if level == 4 and not query.history and hit.get("adjudication_state") in ("superseded", "revoked"):
        return False
    if level == 5:
        if hit.get("adjudication_state") == "wiped":
            return False
        if not (query.history or query.for_ == "precedent") and (
                now_ms - ts) / 86400000 > cfg.get("ruling_everyday_days", 30):
            return False
    return bool(hit.get("retrievable", 1))


def time_weight(level, age_days, cfg, history=False):
    half = cfg.get("half_life_days", {}).get(str(level))
    if history or not half:
        return 1.0
    return max(cfg.get("time_floor", 0.35), 0.5 ** (max(0, age_days) / half))


def linked_rows(db, refs: list[str], *, incoming=False, rels=("quotes", "relays", "rests_on")):
    result = []
    for ref in dict.fromkeys(refs):
        sql = "SELECT * FROM edges WHERE " + ("dst" if incoming else "src") + "=? AND rel IN (" + ",".join(
            "?" for _ in rels) + ")"
        result.extend(dict(r) for r in db.execute(sql, [ref, *rels]))
    return result


def edge_scope(db, ref: str, *, whole_doc=False) -> list[str]:
    row = chunk_by_ref(db, ref)
    if row is None:
        return [ref]
    refs = [row["ref"], row["doc_key"]]
    if whole_doc or "¶" not in ref or row["level"] == 4:
        refs.extend(f"{row['doc_key']}¶{r[0]}" for r in db.execute(
            "SELECT seq FROM chunks WHERE doc_id=?", (row["doc_id"],)))
    return list(dict.fromkeys(refs))


def climb(db, hit: dict) -> list[dict]:
    refs, found, seen = edge_scope(db, hit["ref"]), {}, set()
    for _ in range(2):
        next_refs = []
        for edge in linked_rows(db, refs):
            target = edge["dst"]
            if target in seen:
                continue
            seen.add(target)
            row = chunk_by_ref(db, target)
            if row is None:
                continue
            if row["level"] == 1:
                found[row["ref"]] = {"ref": row["ref"], "level": 1, "text": row["text"],
                    "date": labels.hit_json(row)["date"], "via": edge["rel"],
                    "event_ts": row["event_ts"], "session": row.get("session"),
                    "verified": edge["how"] == "verified", "class": row["class"],
                    "date_unknown": bool(row.get("meta", {}).get("date_unknown"))}
            else:
                next_refs.extend(edge_scope(db, target))
        refs = next_refs
    # Named context is navigation to Dan's related words, not quotation authority.
    scope = edge_scope(db, hit["ref"])
    for edge in context_edges(db, scope):
        target = edge["src"] if edge["dst"] in scope else edge["dst"]
        row = chunk_by_ref(db, target)
        if row and row["level"] == 1 and row["ref"] not in found:
            found[row["ref"]] = {"ref": row["ref"], "level": 1, "text": row["text"],
                "date": labels.hit_json(row)["date"], "via": edge["rel"],
                "event_ts": row["event_ts"], "session": row.get("session"),
                "verified": False, "class": row["class"],
                "date_unknown": bool(row.get("meta", {}).get("date_unknown"))}
    return sorted(found.values(), key=lambda r: r["event_ts"], reverse=True)[:3]


def context_edges(db, scope):
    """Only named sources propagate retrieval relevance; a predecessor edge never does."""
    result = {}
    for ref in dict.fromkeys(scope):
        for row in db.execute("""SELECT * FROM edges WHERE (src=? OR dst=?) AND
            ((rel='replies_to' AND how='explicit') OR
             rel IN ('reply_context','summarizes','annotates','note_summary'))""", (ref, ref)):
            edge = dict(row)
            result[(edge["src"], edge["rel"], edge["dst"])] = edge
    return list(result.values())


def carried_into(db, hit):
    found = {}
    for edge in linked_rows(db, [hit["ref"], hit["doc_key"]], incoming=True):
        target = chunk_by_ref(db, edge["src"])
        if target:
            found[target["ref"]] = {"ref": target["ref"], "level": target["level"],
                                    "state": (target.get("adjudication_state")
                                              or target.get("export_state")), "via": edge["rel"]}
    return list(found.values())


# @beacon[
#   id=opc-memory@attach_context,
#   slice_labels=opc-memory-time,
#   kind=ast,
#   comment=Enriches selected hits with current source context evidence climbs carry links and claim freshness, reading adjudication_state for level 4-5 decisions and export_state for level 3-6 documents instead of one legacy state column; these attachments have no search date window.,
# ]
def attach_context(db, hit, now_ms):
    if hit["level"] == 1:
        row = db.execute("SELECT text FROM chunks WHERE doc_id=? AND seq=1 AND class='context'",
                         (hit["doc_id"],)).fetchone() if hit.get("doc_id") else None
        hit["answering"] = row[0] if row else hit.get("answering")
        hit["context_relation"] = hit.get("meta", {}).get("context_relation") or (
            "annotates" if hit.get("kind") == "note" else "mechanical")
        if hit.get("answering"):
            wording = ("reply to the named message" if hit["context_relation"] == "explicit" else
                       "annotated message" if hit["context_relation"] == "annotates" else "the message before his")
            hit["answering"] = wording + ": " + hit["answering"]
        hit["carried_into"] = carried_into(db, hit)
        targets = [r[0] for r in db.execute("SELECT dst FROM edges WHERE src=? AND rel='mentions'", (hit["ref"],))]
        # Claims are few, and their declared topic/program links plus quoted sessions
        # make this a deterministic freshness signpost, never semantic inference.
        newer = []
        for claim in db.execute("SELECT key,event_ts,meta_json FROM docs WHERE level=4"):
            about = {r[0] for r in db.execute("SELECT dst FROM edges WHERE src=? AND rel='about'", (claim["key"],))}
            quoted = linked_rows(db, [claim["key"], claim["key"] + "¶0", claim["key"] + "¶1"], rels=("quotes",))
            same_session = any((chunk_by_ref(db, e["dst"]) or {}).get("session") == hit.get("session")
                               for e in quoted) if hit.get("session") else False
            if about.intersection(targets) or same_session:
                newer.append((claim["event_ts"], claim["key"].removeprefix("claim:")))
        if newer and hit["event_ts"] > max(newer)[0]:
            hit["newer_than"] = max(newer)[1]
        if hit["class"] == "relayed":
            from memory.quote import find
            original = find(db, hit["text"], classes=("said",))
            hit["verified"] = original.found
            hit["effective_level"] = 1 if original.found else 3
    else:
        hit["climbs_to"] = climb(db, hit)
        if hit["level"] != 5 and any(c["verified"] and c["class"] == "said" for c in hit["climbs_to"]) and not (
                hit["level"] == 4 and (hit.get("adjudication_state") != "active" or hit["stale"]
                                      or hit.get("meta", {}).get("unverified"))):
            hit["effective_level"] = 1
            hit["verified"] = True
        if hit["level"] == 5:
            hit["carried_into"] = []
            for edge in linked_rows(db, [hit["doc_key"]], rels=("appears_in",)):
                target = chunk_by_ref(db, edge["dst"])
                hit["carried_into"].append({"ref": edge["dst"], "level": target["level"] if target else edge["dst_level"],
                    "state": ((target.get("adjudication_state") or target.get("export_state"))
                              if target else None), "via": "appears_in",
                    "ap": target.get("ap") if target else None, "program": target.get("program") if target else None})
    return hit


# @beacon[
#   id=opc-memory@search,
#   slice_labels=opc-memory,opc-memory-time,
#   kind=ast,
#   comment=Searches indexed source versions with an event-since lower bound then RRF copies recency live turns and current evidence context; equal chunks collapse through the integer canonical pair while its target still passes the filters, and the footer prints the typed manifest embed mode with the six ingest marks; no upper bound or historical version selection.,
# ]
def search(db, query: Query | dict, cfg: dict | None = None) -> Answer:
    """Search current indexed sources; event-since selection is not historical availability."""
    started = time.monotonic()
    if isinstance(query, dict):
        query = Query(**query)
    if cfg is None:
        cfg = getattr(db, "config", None) or {}
    now_ms = query.now_ms or int(time.time() * 1000)
    levels, bar = query_levels(query, cfg)
    phrasings = [query.question, *query.also]
    depth, top, k = cfg.get("list_depth", 50), query.top or cfg.get("top", 8), cfg.get("rrf_k", 60)
    rows, scores, ranks, protected = {}, {}, {}, set()
    meaning = None
    meaning_failure = None
    if not query.no_vectors:
        try:
            meaning = vectors.source(db, phrasings, levels, cfg=cfg)
        except Exception as error:
            # Provider details can contain credentials; expose only the failure type.
            meaning_failure = f"query embedding failed: {type(error).__name__}"
    meaning_lists = (meaning or {}).get("lists") or {}
    for level in levels:
        for p, text in enumerate(phrasings):
            expression = keyword_query(text, query.exact)
            keyword = []
            if expression:
                ids = db.execute(f"""SELECT rowid FROM fts_l{level} WHERE fts_l{level} MATCH ?
                    ORDER BY bm25(fts_l{level},1.0,0.5,0.5) LIMIT 200""", (expression,)).fetchall()
                keyword = [r[0] for r in ids]
            supplied = meaning_lists.get(level, meaning_lists.get(str(level), []))
            semantic = supplied[p] if p < len(supplied) else []
            for kind, candidates in (("keyword", keyword), ("meaning", semantic)):
                rank = 0
                for candidate in candidates:
                    cid = candidate[0] if isinstance(candidate, (tuple, list)) else candidate
                    hit = rows.get(cid)
                    if hit is None:
                        hit = row_dict(db.execute(JOINED + " WHERE c.chunk_id=?", (cid,)).fetchone())
                    if hit is None or not passes(hit, query, cfg, now_ms):
                        continue
                    rank += 1
                    rows[cid] = hit
                    weight = 2 if p == 0 else 1
                    if kind == "keyword" and (IDENTIFIER.search(text) or QUOTED.search(text)):
                        weight *= 2
                    scores[cid] = scores.get(cid, 0.0) + weight / (k + rank)
                    ranks.setdefault(cid, {"keyword": None, "meaning": None, "live": False})
                    old = ranks[cid][kind]
                    ranks[cid][kind] = min(old, rank) if old else rank
                    if rank == 1:
                        protected.add(cid)
                    if rank >= depth:
                        break
    # A named source and the words attached to it are one retrieval neighbourhood.
    # Reuse the matched hit's score, without inventing a similarity edge or a boost.
    for cid, hit in list(rows.items()):
        scope = [hit["ref"], hit["doc_key"]]
        for edge in context_edges(db, scope):
            target = edge["dst"] if edge["src"] in scope else edge["src"]
            linked = chunk_by_ref(db, target)
            if linked is None or linked["level"] not in levels or not passes(linked, query, cfg, now_ms):
                continue
            if query.exact and not live_keyword_score(linked["text"], query.exact, query.exact):
                continue
            other = linked["chunk_id"]
            rows.setdefault(other, linked)
            scores[other] = max(scores.get(other, 0), scores[cid])
            ranks.setdefault(other, {"keyword": None, "meaning": None, "live": False})
    collapsed = {}
    for cid, hit in rows.items():
        canon_doc, canon_seq = hit.get("canonical_doc_id"), hit.get("canonical_chunk_index")
        if canon_doc is not None and canon_seq is not None:
            primary = chunk_by_doc_seq(db, canon_doc, canon_seq)
            canonical = primary["ref"] if primary is not None else hit["ref"]
        else:
            primary, canonical = hit, hit["ref"]
        if primary is None or primary["level"] not in levels or not passes(primary, query, cfg, now_ms):
            primary, canonical = hit, hit["ref"]
        entry = collapsed.setdefault(canonical, {**primary, "score": 0, "ranks": {
            "keyword": None, "meaning": None, "live": False}, "protected": False})
        entry["score"] = max(entry["score"], scores[cid])
        entry["protected"] |= cid in protected
        for kind in ("keyword", "meaning"):
            rank, old = ranks[cid][kind], entry["ranks"][kind]
            if rank is not None:
                entry["ranks"][kind] = min(rank, old) if old else rank
    for hit in collapsed.values():
        hit["copies"] = db.execute("SELECT count(*) FROM chunks WHERE norm_sha=? AND retrievable=1",
                                   (hit["norm_sha"],)).fetchone()[0]
        if hit["copies"] > 1:
            hit["score"] *= 1 + 0.1 * min(hit["copies"], 5)
        age = max(0, (now_ms - hit["event_ts"]) / 86400000)
        hit["time_weight"] = (1.0 if hit.get("meta", {}).get("date_unknown") else
                              time_weight(hit["level"], age, cfg, query.history))
        hit["score"] *= hit["time_weight"]
        if query.program and hit["level"] in (1, 2) and db.execute(
                "SELECT 1 FROM edges WHERE src=? AND rel='mentions' AND dst=?",
                (hit["ref"], "program:" + query.program)).fetchone():
            hit["score"] *= 1.5
        hit["stale"] = is_stale(hit, now_ms)
        hit["effective_level"] = hit["level"]
    live_info = {"on": False, "reason": "not requested"}
    if query.live is True or query.live is None and query.for_ == "decide":
        from memory.l1_history import live_turns
        transient = live_turns(db, hours=cfg.get("live_read_hours", 6))
        live_info = db.live_info
        if 1 in levels:
            for doc in transient:
                for chunk in doc["chunks"]:
                    if not chunk.get("retrievable", 1):
                        continue
                    matched = live_keyword_score(chunk["text"], phrasings, query.exact)
                    if not matched:
                        continue
                    hit = {**doc, **chunk, "doc_key": doc["key"], "ref": f"{doc['key']}¶{chunk['seq']}",
                           "meta": doc["meta_json"], "ranks": {"keyword": None, "meaning": None, "live": True},
                           "score": matched * 2 / (k + 1),
                           "time_weight": 1, "copies": 1, "stale": False, "effective_level": 1,
                           "answering": doc["chunks"][1]["text"], "protected": False}
                    if passes(hit, query, cfg, now_ms):
                        collapsed[hit["ref"]] = hit
    blocks, headers, details = {}, {}, {}
    exact_question = normalize(query.question)
    for level in levels:
        candidates = [h for h in collapsed.values() if h["level"] == level]
        def ordering(hit):
            state = (0 if hit.get("adjudication_state") in (None, "active") and not hit["stale"] else
                     1 if hit["stale"] else 2) if level == 4 else 0
            exact = bool(exact_question and exact_question in normalize(hit["text"]))
            event = now_ms if hit.get("meta", {}).get("date_unknown") else hit["event_ts"]
            return not exact, state, -hit["score"], -event, hit["ref"]
        candidates.sort(key=ordering)
        selected = candidates[:top]
        for winner in (h for h in candidates if h["protected"] and h not in selected):
            for pos in range(len(selected) - 1, -1, -1):
                if not selected[pos]["protected"]:
                    selected[pos] = winner
                    break
            else:
                selected.append(winner)
        selected.sort(key=ordering)
        blocks[str(level)] = []
        for h in selected:
            enriched = attach_context(db, h, now_ms)
            rendered = labels.hit_json(enriched, now_ms=now_ms)
            headers[rendered["ref"]] = labels.hit_header(enriched, now_ms=now_ms)
            details[rendered["ref"]] = enriched
            blocks[str(level)].append(rendered)
    bar_result = None
    if bar is not None:
        all_hits = [h for block in blocks.values() for h in block]
        at_bar = [h for h in all_hits if h.get("effective_level", h["level"]) in bar and not h.get("stale")
                  and not (h["level"] == 1 and h["class"] not in ("said", "relayed"))]
        joined = ", ".join(str(n) for n in bar)
        newest = max((h["date"][:10] for h in at_bar if h["date"]), default="date unknown")
        claim_count = sum(h["level"] == 4 and (h.get("adjudication_state") or h.get("state")) == "active"
                          for h in at_bar)
        if at_bar:
            line = f"AT THE BAR (levels {joined}): {len(at_bar)} hits, newest {newest} · {claim_count} claim active"
        else:
            leads = ", ".join(f"L{n} ×{len(block)}" for n, block in blocks.items() if block) or "none"
            line = f"NOTHING AT THE BAR (levels {joined}) · leads below it: {leads}"
        bar_result = {"levels": bar, "met": bool(at_bar), "line": line}
    reason = "disabled by --no-vectors" if query.no_vectors else (
        meaning_failure or (meaning or {}).get("reason") or "not built yet (piece B)")
    footer = {"searched": levels, "keyword": True, "meaning": bool(meaning_lists),
              "meaning_model": (meaning or {}).get("model"),
              "meaning_reason": None if meaning_lists else reason,
              "embed_mode": (meaning or {}).get("mode") or get_manifest(db)["embed_mode"],
              "live": live_info, "index": _index_marks(db),
              "elapsed_s": round(time.monotonic() - started, 3)}
    answer = Answer(query={**asdict(query), "levels": levels}, levels=blocks, bar=bar_result, footer=footer)
    answer._headers = headers
    answer._details = details
    return answer


def _index_marks(db) -> dict:
    """The six ingest marks a footer prints, read from the typed v3 tables."""
    marks = get_all_watermarks(db)
    return {"l1_archived_at": (marks.get("l1_history") or {}).get("cursor_int"),
            "l2_scan_at": (marks.get("l2_sessions") or {}).get("scan_ts"),
            "l3_commit": (marks.get("l3_nexus") or {}).get("cursor_text"),
            "l3_history_archived_at": (marks.get("l3_history") or {}).get("cursor_int"),
            "l4_claims_seq": (marks.get("l4_claims") or {}).get("cursor_int"),
            "l45_commit": (marks.get("l4_claims") or {}).get("cursor_text")}


def render_json(answer: Answer) -> str:
    return json.dumps(answer, ensure_ascii=False, indent=2)


# @beacon[
#   id=opc-memory@render_text,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Renders concise labelled search blocks: compact hit header, hit text, canonical ref, optional bar line, and compact index/meaning footer; omits ↳ pre-context and edge echoes (use mem show, mem walk, or --json for those).,
# ]
def render_text(answer: Answer) -> str:
    """Render concise labelled search results: header, text, and canonical ref per hit."""
    lines = []
    now_ms = answer["query"].get("now_ms")
    for level, hits in answer["levels"].items():
        name = labels.LEVELS[int(level)]
        lines.append(f"── LEVEL {level} · {name} · {str(len(hits)) + ' hits' if hits else 'nothing'} ──")
        for hit in hits:
            lines.append(getattr(answer, "_headers", {}).get(hit["ref"]) or labels.hit_header(hit, now_ms=now_ms))
            lines.extend("   " + line for line in hit["text"].splitlines())
            lines.append("   ref " + hit["ref"])
    if answer["bar"]:
        lines.append(answer["bar"]["line"])
    f = answer["footer"]
    searched = "–".join(("L" + str(f["searched"][0]), "L" + str(f["searched"][-1]))) if len(
        f["searched"]) == 6 else ",".join("L" + str(n) for n in f["searched"])
    meaning = f"meaning ✓ {f['meaning_model']}" if f["meaning"] else f"meaning ✗ keyword only ({f['meaning_reason']})"
    live = f["live"]
    live_text = None
    if live["on"]:
        live_text = (f"live: {live.get('turns', 0)} turns from "
                     f"{', '.join(live.get('sessions') or []) or 'recent Managers'} "
                     f"({live.get('age_seconds', 0)} s old)")
    elif live.get("reason") and live["reason"] != "not requested":
        live_text = f"live: off ({live['reason']})"
    watermark = f["index"].get("l1_archived_at")
    l1 = datetime.fromtimestamp(int(watermark) / 1000, NY).strftime("%Y-%m-%d %H:%M") if watermark else "not filled"
    history_watermark = f["index"].get("l3_history_archived_at")
    history = datetime.fromtimestamp(int(history_watermark) / 1000, NY).strftime(
        "%Y-%m-%d %H:%M") if history_watermark else "not filled"
    l3_commit = f["index"].get("l3_commit")
    l3_short = str(l3_commit)[:8] if l3_commit else "not filled"
    index_parts = ([f"L1/hist {l1}"] if history == l1 else [f"L1 {l1}", f"hist {history}"]) + [f"L3 {l3_short}"]
    footer_parts = [f"searched {searched}", "keyword ✓", meaning]
    if live_text:
        footer_parts.append(live_text)
    footer_parts.append("index " + " · ".join(index_parts))
    footer_parts.append(f"{f['elapsed_s']:.2f} s")
    lines.append(" · ".join(footer_parts))
    return "\n".join(lines)
