"""§2.1: the six levels and the one line every hit prints.

LEVELS, AUTHORS, KINDS and CLASSES are the locked vocabulary; kind_of_title is
the level-3 kind table; label, hit_header and hit_json turn one joined index row
(document columns plus its chunk, and any fields search computed) into the text
header and the JSON hit object.

Meta keys read here, as the readers write them:
  L2  quotes {spans, verified}       -> "v of n quotes verified → L1"
  L3  stream_root                     -> "modified … · no date per line"
      date_basis "program-created"    -> "program created … · updated …"
      relayed {ref, verified}         -> "relayed ✓ L1 turn …"
  L4  kind, scope, holds_until, quotes -> the claim label and header
  L5  outcome, bar, bar_met, rests_on  -> the ruling label and header
  L6  (title and ap only)

hit_header is one line: its bracketed label first, then the date in
America/New_York with EST/EDT and the age in days, then where it lives, then
the ranks that brought it. hit_json carries the same label without brackets.
"""
from __future__ import annotations

import atexit
from datetime import datetime, timezone
import json
import re
import sys
import time
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from anchor_ids import leading_ap, own_ap

NY = ZoneInfo("America/New_York")
UTC = timezone.utc

LEVELS = {
    1: "Dan's own words",
    2: "The Manager's Anchor Points",
    3: "Program records, reports, Manager replies and agent-written context",
    4: "Claims",
    5: "Proxy decisions and their grill notes",
    6: "Dan's Anchor Docks",
}
AUTHORS = {
    1: "dan",
    2: "manager",
    3: "program-agent",
    4: "claim-writer",
    5: "desk",
    6: "human-curated",
}
KINDS = {
    1: ("turn", "note"),
    2: ("anchor-point", "forklift", "sub-session"),
    3: ("card", "for-human", "skyview", "decision", "steer", "result", "spec",
        "detail", "boom-answer", "recon", "job", "state", "root", "html-report",
        "residue", "field-notes", "board", "sub-session-page", "other",
        "assistant-turn", "note-summary", "reply-context"),
    4: ("claim",),
    5: ("ruling",),
    6: ("dock-page",),
}
CLASSES = {
    1: ("said", "pasted", "unsure", "relayed"),
    2: ("manager",),
    3: ("program", "relayed"),
    4: ("claim",),
    5: ("ruling", "note"),
    6: ("curated",),
}
CONTEXT = "context"
# AUTHORS remains the default per level, not an exclusive level-to-author map.
AUTHOR_VALUES = frozenset(AUTHORS.values())
KIND_AUTHORS = {"note": "dan", "assistant-turn": "manager",
                "note-summary": "program-agent", "reply-context": "program-agent"}
AGENT_CONTEXT_KINDS = frozenset(("note-summary", "reply-context"))

STREAM_KINDS = frozenset(("residue", "field-notes", "board", "sub-session-page"))
# Program Core kinds projected onto the Desk's existing level-3 vocabulary.
# Unknown records and pages outside programs keep the title/tag/path fallback.
RECORD_KINDS = {
    "program": "root", "skyview": "skyview", "spec": "spec", "brief": "spec",
    "card": "card", "conductor_state": "state", "ledger": "state", "scope": "other",
    "socket": "result", "decision": "decision", "consolidation": "result",
    "audit": "other", "verdict": "result", "report": "result", "human": "for-human",
    "steer": "steer", "qa": "boom-answer", "log": "other", "note": "detail",
    "page": None, "unknown": None,
}
_AP = re.compile(r"\[ap:([A-Za-z0-9]{4,8})\]", re.I)
_AP_CORE = re.compile(r"[A-Za-z0-9]{4,8}")
_KIND_STORE = None
_KIND_STORE_TRIED = False
_HTML_REPORT = re.compile(
    r"(?:^|/)(?:artifacts/[^/]+/index\.html|reports/\d{4}/\d{2}/[^/]+/index\.html)$",
    re.I)
LEAD = r"^(?:[^\w]+[\s]*)?"


def _mark(text: str) -> str:
    """Drop the emoji variation selector so titles match the locked marks."""
    return text.replace("\ufe0f", "")


def _title_core(title) -> str:
    """Remove the shared own-ID span, preserving decoration and later citations."""
    text = str(title or "")
    own = leading_ap(text)
    if own:
        text = text[:own.start()] + text[own.end():]
    return _mark(text).strip()


def _tag_set(tags) -> set[str]:
    if isinstance(tags, str):
        tags = re.split(r"[\s,]+", tags)
    found = set()
    for tag in tags or ():
        text = str(tag).replace("<u>", "").replace("</u>", "").strip()
        if text.startswith("#"):
            text = text[1:]
        if text:
            found.add(text.casefold())
    return found


def _has_tag(tags: set[str], base: str) -> bool:
    return base in tags or any(tag.startswith(base + "--") for tag in tags)


def _prefix(title: str, *patterns: str) -> bool:
    return any(re.match(pattern, title, re.I) for pattern in patterns)


def _stored_kind(ap: str) -> str | None:
    """Read through one process-scoped Store.reader, closed at exit; never cache kinds."""
    global _KIND_STORE, _KIND_STORE_TRIED
    try:
        from engine.meta.records import record
        from engine.store import Store
        if not _KIND_STORE_TRIED:
            _KIND_STORE_TRIED = True
            _KIND_STORE = Store.reader()
            atexit.register(_KIND_STORE.close)
        row = record(_KIND_STORE, ap) if _KIND_STORE is not None else None
        kind = row["kind"] if row is not None else None
        return kind if isinstance(kind, str) else None
    except Exception:  # noqa: BLE001 — the Workflowy-only fallback must always remain available
        return None


# @beacon[
#   id=opc-memory@kind_of_title,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Reads the shared own AP-ID's Program Core kind through one reused read-only Store handle and maps it to the Desk vocabulary; unavailable or unknown kinds and outside pages fall back to titles tags and paths with Results verdicts and FINALs ahead of scales.,
# ]
def kind_of_title(title, tags=(), path=None) -> str:
    """Shared own ID and stored kind first; otherwise Workflowy title/tag/path rules."""
    own = own_ap(title)
    if own:
        kind = RECORD_KINDS.get(_stored_kind(own))
        if kind is not None:
            return kind
    text = _title_core(title)
    found = _tag_set(tags)
    path = str(path or "").replace("\\", "/")
    name = path.rsplit("/", 1)[-1].casefold()

    if _has_tag(found, "prog-card") or _prefix(text, r"📇\s*Card\b") or name == "card.md":
        return "card"
    if _has_tag(found, "prog-human") or _prefix(text, r"🗣\s*For the human\b"):
        return "for-human"
    if _prefix(text, r"🔭\s*SkyView\b"):
        return "skyview"
    if (_has_tag(found, "prog-result") or _has_tag(found, "prog-verdict")
            or _prefix(text, rf"{LEAD}(?:RESULT|CONSOLIDATION|FINAL|PREFIX|GO|NO[- ]GO|AMEND)\b")):
        return "result"
    if _prefix(text, r"⚖", rf"{LEAD}DECISION\b", rf"{LEAD}Ruling\b"):
        return "decision"
    if _has_tag(found, "prog-steer") or _prefix(text, r"📨\s*Steer\b"):
        return "steer"
    if _prefix(text, r"📐"):
        return "spec"
    if _prefix(text, r"📎"):
        return "detail"
    if _prefix(text, r"🧾\s*Answer\b", r"💬"):
        return "boom-answer"
    if _has_tag(found, "prog-recon") or _prefix(text, rf"{LEAD}Pre-pass\b"):
        return "recon"
    if _prefix(text, r"⚡\s*(?:QUICK|HELPER)\b", rf"{LEAD}DISPATCHED\b",
               r"🔧\s*Support\b"):
        return "job"
    if _has_tag(found, "prog-state") or _prefix(text, rf"{LEAD}ConductorState\b"):
        return "state"
    if _has_tag(found, "prog-root") or _prefix(text, rf"{LEAD}PROGRAM\b\s*·"):
        return "root"
    if _HTML_REPORT.search(path):
        return "html-report"
    if _prefix(text, rf"{LEAD}RESIDUE\b"):
        return "residue"
    if _prefix(text, rf"{LEAD}(?:MANAGER\s+)?FIELD NOTES\b"):
        return "field-notes"
    if _prefix(text, rf"{LEAD}BOARD\b"):
        return "board"
    if _prefix(text, rf"{LEAD}SUB-SESSIONS?\b"):
        return "sub-session-page"
    return "other"


def _meta(hit: dict) -> dict:
    meta = hit.get("meta")
    if isinstance(meta, str):
        try:
            meta = json.loads(meta)
        except ValueError:
            meta = {}
    if not isinstance(meta, dict):
        meta = {}
    if not meta:
        raw = hit.get("meta_json")
        if raw:
            try:
                parsed = json.loads(raw) if isinstance(raw, str) else raw
            except ValueError:
                parsed = {}
            if isinstance(parsed, dict):
                meta = parsed
    return meta


def _level(hit: dict) -> int:
    try:
        return int(hit.get("level") or 1)
    except (TypeError, ValueError):
        return 1


def _clean(value) -> str:
    return " ".join(str(value).split()) if value is not None else ""


def _ap(value) -> str | None:
    if not value:
        return None
    text = str(value).strip()
    found = _AP.search(text)
    if found:
        return f"[ap:{found.group(1).upper()}]"
    if _AP_CORE.fullmatch(text):
        return f"[ap:{text.upper()}]"
    return text


def _int_ts(value) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, datetime):
        moment = value if value.tzinfo else value.replace(tzinfo=UTC)
        return int(moment.timestamp() * 1000)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if re.fullmatch(r"-?\d+(?:\.\d+)?", text):
            return int(float(text))
        try:
            moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=UTC)
        return int(moment.timestamp() * 1000)
    return None


def _local(ts: int) -> datetime:
    return datetime.fromtimestamp(ts / 1000, NY)


def _stamp(ts: int) -> str:
    return _local(ts).strftime("%Y-%m-%d %H:%M %Z")


def _day(ts: int) -> str:
    return _local(ts).strftime("%Y-%m-%d")


def _iso(ts: int | None) -> str | None:
    return _local(ts).isoformat(timespec="seconds") if ts is not None else None


def _age(event_ts: int | None, now_ms: int) -> float:
    if event_ts is None:
        return 0.0
    return max(0.0, (now_ms - event_ts) / 86_400_000)


def _until_day(value) -> str:
    if isinstance(value, str):
        text = value.strip()
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
            return text
    ts = _int_ts(value)
    return _day(ts) if ts is not None else _clean(value)


def _doc(hit: dict) -> str | None:
    value = hit.get("doc_key") or hit.get("doc") or hit.get("key")
    if not value:
        ref = hit.get("ref")
        if ref:
            value = str(ref).rpartition("¶")[0]
    return str(value) if value else None


def _seq(hit: dict) -> int | None:
    value = hit.get("seq")
    if value is not None:
        try:
            return int(value)
        except (TypeError, ValueError):
            pass
    ref = hit.get("ref")
    if ref:
        _, sep, tail = str(ref).rpartition("¶")
        if sep and tail.isdigit():
            return int(tail)
    return None


def _ref(hit: dict) -> str | None:
    ref = hit.get("ref")
    if ref:
        return str(ref)
    doc, seq = _doc(hit), _seq(hit)
    if doc and seq is not None:
        return f"{doc}¶{seq}"
    return doc


def _event_ts(hit: dict, meta: dict) -> int | None:
    if meta.get("date_unknown"):
        return None
    written = meta.get("written") if isinstance(meta.get("written"), dict) else {}
    for value in (hit.get("event_ts"), hit.get("ts"), meta.get("said_at"),
                  meta.get("written_at"), written.get("at"), hit.get("modified_ts"),
                  meta.get("modified_ts")):
        ts = _int_ts(value)
        if ts is not None:
            return ts
    return None


def _turn_short(value) -> str | None:
    """The first 8 characters of a turn id, from a ref, a document key or an id."""
    if isinstance(value, dict):
        meta = _meta(value)
        value = (meta.get("turn_id") or value.get("turn_id") or value.get("turn")
                 or meta.get("turn") or _doc(value))
    if not value:
        return None
    text = str(value)
    if "#" in text:
        text = text.split("#", 1)[1]
    text = text.split("¶", 1)[0]
    if re.fullmatch(r"[0-9A-Fa-f]{8}-[0-9A-Fa-f-]{4,}", text):
        return text[:8]
    if re.fullmatch(r"s\d+", text):
        return text
    if re.fullmatch(r"[0-9A-Fa-f]{8}", text):
        return text
    return text[:8] or None


def _num(value) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _ranks(hit: dict) -> tuple:
    ranks = hit.get("ranks") if isinstance(hit.get("ranks"), dict) else {}

    def pick(*names):
        for name in names:
            value = ranks.get(name) if name in ranks else hit.get(name)
            if value is not None:
                return value
        return None

    return (pick("keyword", "kw", "keyword_rank", "kw_rank", "rank_keyword"),
            pick("meaning", "semantic", "meaning_rank", "rank_meaning"),
            pick("live", "is_live"))


def _quote_counts(hit: dict, meta: dict) -> tuple[int, int] | None:
    quotes = meta.get("quotes")
    if isinstance(quotes, dict) and quotes.get("spans") is not None:
        return int(quotes["spans"]), int(quotes.get("verified") or 0)
    marker = hit.get("quotes_verified", meta.get("quotes_verified"))
    if isinstance(marker, dict) and marker.get("spans") is not None:
        return int(marker["spans"]), int(marker.get("verified") or 0)
    if isinstance(marker, (list, tuple)) and len(marker) == 2:
        return int(marker[0]), int(marker[1])
    return None


def _claim_verified(hit: dict, meta: dict) -> bool:
    marker = meta.get("quotes_verified", hit.get("quotes_verified"))
    if isinstance(marker, bool):
        return marker
    if isinstance(marker, (int, float)):
        return marker > 0
    if isinstance(marker, dict):
        spans, verified = marker.get("spans"), marker.get("verified")
        return spans is not None and bool(verified) and verified == spans
    quotes = meta.get("quotes")
    if isinstance(quotes, list) and quotes:
        states = [q.get("verified") for q in quotes
                  if isinstance(q, dict) and "verified" in q]
        return bool(states) and all(bool(state) for state in states)
    return False


def _relayed(hit: dict, meta: dict) -> tuple[str, bool] | None:
    value = meta.get("relayed")
    if isinstance(value, dict):
        ref = value.get("ref") or value.get("turn") or value.get("climbs_to")
        verified = value.get("verified", hit.get("verified", False))
        if ref:
            return str(ref), bool(verified)
    elif isinstance(value, str) and value:
        return value, bool(hit.get("verified"))
    ref = meta.get("relayed_ref") or hit.get("relayed_ref") or hit.get("relayed_to")
    verified = meta.get("relayed_verified", hit.get("relayed_verified"))
    if not ref:
        climbs = hit.get("climbs_to") or []
        if climbs and isinstance(climbs[0], dict):
            ref = climbs[0].get("ref")
            if verified is None:
                verified = climbs[0].get("verified", hit.get("verified", False))
    if ref:
        return str(ref), bool(verified)
    return None


def _quote_entry(hit: dict, meta: dict) -> dict | None:
    quotes = meta.get("quotes")
    entries = []
    if isinstance(quotes, list):
        for quote in quotes:
            if isinstance(quote, dict):
                entries.append(quote)
            elif isinstance(quote, str):
                entries.append({"ref": quote})
    if not entries:
        for key in ("quote_ref", "quote", "source_ref"):
            if hit.get(key):
                return {"ref": hit[key]}
        return None
    return max(entries, key=lambda entry: _int_ts(entry.get("said_at")) or 0)


def _stream_root(hit: dict, meta: dict) -> bool:
    return bool(meta.get("stream_root")) or hit.get("kind") in STREAM_KINDS


def _book_record(hit: dict, meta: dict) -> bool:
    doc = _doc(hit) or ""
    if "PROGRAM.md#" in doc:
        return True
    basis = str(meta.get("date_basis") or hit.get("date_basis") or "").casefold()
    if basis in ("program", "program-created", "program_created"):
        return True
    if meta.get("book") is True or hit.get("book") is True:
        return True
    if str(meta.get("record") or "").casefold() == "book":
        return True
    return str(hit.get("record_date") or "").casefold() in ("program", "program-created")


def _ap_title(hit: dict, meta: dict) -> str:
    ap = _ap(hit.get("ap") or meta.get("ap"))
    title = _clean(hit.get("title") or meta.get("title"))
    if ap and title.startswith(ap):
        title = title[len(ap):].strip()
    return " ".join(part for part in (ap, title) if part)


def _doc_id(hit: dict, pattern: str) -> str | None:
    meta = _meta(hit)
    for value in (meta.get("id"), hit.get("id"), hit.get("claim_id"),
                  hit.get("ruling_id")):
        if value:
            found = re.search(pattern, str(value))
            if found:
                return found.group(0)
    doc = _doc(hit) or ""
    found = re.search(pattern, doc)
    return found.group(0) if found else None


def _rest_short(entry) -> str | None:
    if isinstance(entry, dict):
        ref = entry.get("ref") or entry.get("id") or entry.get("climbs_to")
        level = entry.get("level")
    else:
        ref, level = str(entry), None
    if not ref:
        return None
    text = str(ref)
    if text.startswith("claim:"):
        found = re.search(r"CLM-\d{8}-\d{3}", text)
        if found:
            return found.group(0)
    if text.startswith("ruling:"):
        found = re.search(r"DR-\d{8}-\d{3}", text)
        if found:
            return found.group(0)
    if level == 1:
        short = _turn_short(text)
        return f"L1 turn {short}" if short else _clean(text)
    return _clean(text)


def _when(hit: dict, meta: dict, level: int, now_ms: int) -> list[str]:
    ts = _event_ts(hit, meta)
    if level == 3 and _stream_root(hit, meta):
        modified = _int_ts(hit.get("modified_ts")) or ts
        first = (f"modified {_stamp(modified)}" if modified is not None
                 else "modified date unknown")
        return [first, f"{int(_age(modified, now_ms))} d ago", "no date per line"]
    if level == 3 and _book_record(hit, meta):
        created = _int_ts(meta.get("program_created")) or ts
        if created is None:
            return ["program created date unknown"]
        updated = (_int_ts(hit.get("modified_ts")) or _int_ts(meta.get("updated_ts"))
                   or created)
        return [f"program created {_day(created)} ({int(_age(created, now_ms))} d ago)",
                f"updated {_stamp(updated)}"]
    if ts is None:
        return ["date unknown"]
    if level == 4:
        return [f"said {_day(ts)} ({int(_age(ts, now_ms))} d ago)"]
    return [_stamp(ts), f"{int(_age(ts, now_ms))} d ago"]


def _location(hit: dict, meta: dict, level: int) -> list[str]:
    if level == 1:
        parts = []
        session = _clean(hit.get("session"))
        if session:
            parts.append(session)
        if hit.get("kind") == "note":
            place = _ap_title(hit, meta) or _clean(hit.get("path")) or _doc(hit)
            return parts + ([place] if place else [])
        turn, seq = _turn_short(hit), _seq(hit)
        if turn:
            parts.append(f"turn {turn}" + (f" ¶{seq}" if seq is not None else ""))
        elif seq is not None:
            parts.append(f"¶{seq}")
        return parts
    if level == 2:
        parts = []
        session = _clean(hit.get("session"))
        if session:
            parts.append(session)
        place = _ap_title(hit, meta)
        if place:
            parts.append(place)
        return parts
    if level == 3:
        if hit.get("kind") in ("assistant-turn", "reply-context", "note-summary"):
            return [part for part in (_clean(hit.get("session")), _ap_title(hit, meta),
                                      _doc(hit)) if part]
        if _stream_root(hit, meta):
            place = _ap_title(hit, meta) or _clean(hit.get("path"))
            return [place] if place else []
        parts = []
        program = _ap(hit.get("program") or meta.get("program"))
        if program:
            parts.append(f"program {program}")
        place = _ap_title(hit, meta) or _clean(hit.get("path"))
        if place:
            parts.append(place)
        return parts
    if level == 4:
        parts = []
        holds = meta.get("holds_until")
        if holds:
            parts.append(f"holds until {_until_day(holds)}")
        else:
            parts.append("holds until replaced")
        claim_id = _doc_id(hit, r"CLM-\d{8}-\d{3}")
        if claim_id:
            parts.append(claim_id)
        entry = _quote_entry(hit, meta)
        ref = (entry or {}).get("ref")
        if ref:
            short = _turn_short(ref)
            verified = (entry or {}).get("verified")
            if verified is None:
                verified = bool(hit.get("verified") or _claim_verified(hit, meta)) and not meta.get("unverified")
            if short:
                mark = "✓" if verified else "✗"
                parts.append(f"quotes L1 turn {short} {mark}")
        return parts
    if level == 5:
        parts = []
        program = _ap(hit.get("program") or meta.get("program"))
        if program:
            parts.append(f"program {program}")
        bar = meta.get("bar") or hit.get("bar")
        if isinstance(bar, (list, tuple)) and bar:
            numbers = "+".join(str(_num(item) if _num(item) is not None else item)
                               for item in bar)
            met = meta.get("bar_met", hit.get("bar_met"))
            if met is True:
                parts.append(f"bar {numbers} met")
            elif met is False:
                parts.append(f"bar {numbers} not met")
            else:
                parts.append(f"bar {numbers}")
        rests = meta.get("rests_on") or hit.get("rests_on")
        if isinstance(rests, (list, tuple)) and rests:
            short = _rest_short(rests[0])
            if short:
                more = len(rests) - 1
                parts.append(f"rests on {short}" + (f" +{more}" if more else ""))
        ruling_id = _doc_id(hit, r"DR-\d{8}-\d{3}")
        if ruling_id:
            parts.append(ruling_id)
        return parts
    if level == 6:
        place = _ap_title(hit, meta) or _clean(hit.get("path"))
        return [place] if place else []
    return []


def _rank_line(hit: dict) -> str:
    kw, meaning, live = _ranks(hit)
    parts = []
    if _num(kw) is not None:
        parts.append(f"kw #{_num(kw)}")
    if _num(meaning) is not None:
        parts.append(f"meaning #{_num(meaning)}")
    if live:
        parts.append("live")
    return " · ".join(parts)


# @beacon[
#   id=opc-memory@label,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Renders the locked level and kind labels; note words stay L1 and assistant turns and agent-written note or Reply context stay visibly distinct at L3.,
# ]
def label(hit: dict) -> str:
    """The bracketed label's content; hit_header wraps it and hit_json keeps it bare."""
    if hit.get("label"):
        return str(hit["label"])
    level = _level(hit)
    meta = _meta(hit)
    if level == 1:
        cls = hit.get("class") or hit.get("class_") or CLASSES[1][0]
        return f"L1·note·{cls}" if hit.get("kind") == "note" else f"L1·{cls}"
    if level == 2:
        text = "L2·manager"
        counts = _quote_counts(hit, meta)
        if counts and counts[0]:
            spans, verified = counts
            text += f" · {verified} of {spans} quotes verified"
            if verified:
                text += " → L1"
        return text
    if level == 3:
        kind = hit.get("kind") or kind_of_title(hit.get("title") or "",
                                                hit.get("tags") or (), hit.get("path"))
        text = f"L3·{kind}"
        if kind in AGENT_CONTEXT_KINDS:
            text += " · agent-written, not Dan"
        elif kind == "assistant-turn":
            text += " · the Manager, not Dan"
        if (hit.get("class") or hit.get("class_") or meta.get("class")) == "relayed":
            relay = _relayed(hit, meta)
            short = _turn_short(relay[0]) if relay else None
            if relay and short:
                text += f" · relayed {'✓' if relay[1] else '✗'} L1 turn {short}"
            else:
                text += " · relayed"
        return text
    if level == 4:
        parts = ["L4·claim", meta.get("kind") or hit.get("claim_kind")
                 or hit.get("scope_kind"), meta.get("scope") or hit.get("scope"),
                 hit.get("state") or meta.get("state")]
        return "·".join(str(part) for part in parts if part)
    if level == 5:
        parts = ["L5·ruling", meta.get("outcome") or hit.get("outcome"),
                 hit.get("state") or meta.get("state")]
        return "·".join(str(part) for part in parts if part)
    if level == 6:
        return "L6·dock"
    return f"L{level}"


# @beacon[
#   id=opc-memory@hit_header,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Prints every hit with level kind author date age location and ranks; legacy undated notes say date unknown and agent-written context is never labelled as Dan.,
# ]
def hit_header(hit: dict, now_ms: int | None = None) -> str:
    """The one-line text header for one hit; search prints the text and ref below it."""
    now = int(now_ms) if now_ms is not None else int(time.time() * 1000)
    level = _level(hit)
    meta = _meta(hit)
    when = _when(hit, meta, level, now)
    pieces: list[str] = []
    first = f"[{label(hit)}]"
    if when:
        first += " " + when[0]
    pieces.append(first)
    pieces.extend(when[1:])
    pieces.append("author " + str(hit.get("author") or KIND_AUTHORS.get(hit.get("kind")) or AUTHORS.get(level)))
    pieces.append("kind " + str(hit.get("kind") or KINDS.get(level, ("other",))[0]))
    pieces.extend(_location(hit, meta, level))
    ranks = _rank_line(hit)
    if ranks:
        pieces.append(ranks)
    newer = hit.get("newer_than") or meta.get("newer_than")
    if newer:
        pieces.append(f"newer than {_clean(newer)} on this")
    return " · ".join(piece for piece in pieces if piece)


def _quotes_json(hit: dict, meta: dict):
    if "quotes_verified" in hit:
        return hit["quotes_verified"]
    quotes = meta.get("quotes")
    if isinstance(quotes, dict) and ("spans" in quotes or "verified" in quotes):
        return {"spans": quotes.get("spans"), "verified": quotes.get("verified")}
    return None


def _effective(hit: dict, meta: dict, level: int, now_ms: int) -> int:
    given = hit.get("effective_level")
    if given is not None:
        try:
            return int(given)
        except (TypeError, ValueError):
            pass
    if level in (2, 3) and hit.get("verified"):
        return 1
    if (level == 4 and _claim_verified(hit, meta) and not meta.get("unverified")
            and (hit.get("state") or meta.get("state")) == "active"
            and not _stale(hit, meta, level, now_ms)):
        return 1
    return level


def _stale(hit: dict, meta: dict, level: int, now_ms: int) -> bool:
    given = hit.get("stale")
    if isinstance(given, bool):
        return given
    if level != 4:
        return False
    until = _int_ts(meta.get("holds_until"))
    return bool(until is not None and until < now_ms)


def _copies(hit: dict) -> int:
    value = hit.get("copies")
    if value is None:
        return 1
    try:
        return int(value)
    except (TypeError, ValueError):
        return 1


def _climbs(items) -> list[dict]:
    result = []
    for item in items or ():
        if not isinstance(item, dict):
            continue
        entry = {"ref": item.get("ref"), "level": _num(item.get("level")),
                 "text": item.get("text") or "", "date": item.get("date"),
                 "via": item.get("via") or "quotes"}
        if not entry["date"] and not item.get("date_unknown"):
            ts = _int_ts(item.get("event_ts") if item.get("event_ts") is not None
                         else item.get("ts"))
            if ts is not None:
                entry["date"] = _iso(ts)
        result.append(entry)
    return result


def _carried(items) -> list[dict]:
    result = []
    for item in items or ():
        if not isinstance(item, dict):
            continue
        result.append({"ref": item.get("ref"), "level": _num(item.get("level")),
                       "state": item.get("state")})
    return result


# @beacon[
#   id=opc-memory@hit_json,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Builds the complete JSON hit object with source-aware authorship and authority; explicitly undated notes and their climbs keep null dates rather than a Unix epoch date.,
# ]
def hit_json(hit: dict, now_ms: int | None = None) -> dict:
    """The JSON hit object §2.1 locks: every key present, unset values null."""
    now = int(now_ms) if now_ms is not None else int(time.time() * 1000)
    level = _level(hit)
    meta = _meta(hit)
    ts = _event_ts(hit, meta)
    cls = hit.get("class") or hit.get("class_") or CLASSES.get(level, ("program",))[0]
    kind = hit.get("kind")
    if not kind and level == 3:
        kind = kind_of_title(hit.get("title") or "", hit.get("tags") or (),
                             hit.get("path"))
    if not kind:
        kind = KINDS.get(level, ("other",))[0]
    kw, meaning, live = _ranks(hit)
    if live is None:
        live = hit.get("live")
    return {
        "ref": _ref(hit),
        "level": level,
        "label": label(hit),
        "class": cls,
        "author": hit.get("author") or KIND_AUTHORS.get(kind) or AUTHORS.get(level),
        "kind": kind,
        "doc": _doc(hit),
        "seq": _seq(hit),
        "date": _iso(ts),
        "event_ts": ts,
        "age_days": round(_age(ts, now), 1) if ts is not None else None,
        "session": hit.get("session"),
        "program": hit.get("program"),
        "ap": _ap(hit.get("ap")),
        "title": hit.get("title"),
        "path": hit.get("path"),
        "text": hit.get("text") or "",
        "heading": hit.get("heading"),
        "answering": hit.get("answering"),
        "ranks": {"keyword": _num(kw), "meaning": _num(meaning), "live": bool(live)},
        "score": hit.get("score"),
        "time_weight": hit.get("time_weight", 1.0),
        "verified": hit.get("verified"),
        "quotes_verified": _quotes_json(hit, meta),
        "effective_level": _effective(hit, meta, level, now),
        "state": hit.get("state") or meta.get("state"),
        "stale": _stale(hit, meta, level, now),
        "copies": _copies(hit),
        "climbs_to": _climbs(hit.get("climbs_to")),
        "carried_into": _carried(hit.get("carried_into")),
    }
