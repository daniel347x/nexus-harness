"""Desk records and the deterministic bar and gate (spec rev 1 §§2.5, 8.4).

These functions do not write or send. ``evaluate`` returns an Evaluation with
one-line reasons, script-computed rests_on, and annotated notes. Modes may carry
``fresh_days`` and ``now_ms`` for an explicit clock in tests; stored YAML does not.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
import re
import time
from zoneinfo import ZoneInfo

from memory import formats, quote

OUTCOMES = ("settled", "going-ahead", "decided", "to-dan", "to-manager", "parked", "returned")
# Sent to the asking program, in the ruling voice (--rules --under the permission page) or, returned, as a message.
TO_PROGRAM = ("settled", "going-ahead", "decided", "returned")
# Open until closed: what waits on Dan, and what the Desk passed up to the Manager.
CARDS = ("to-dan", "to-manager")
# Settled without Dan, as `oc.sh desk settled` lists them.
WITHOUT_DAN = ("settled", "going-ahead", "decided")
EASTERN = ZoneInfo("America/New_York")


class DeskModesUnreadable(RuntimeError):
    """Raised when Room.desk_modes() cannot be read or omits the required 'default' scope."""


def iso(value=None) -> str:
    """An epoch millisecond value, datetime or ISO string as UTC ISO text."""
    if value is None:
        value = time.time() * 1000
    if isinstance(value, (int, float)):
        value = datetime.fromtimestamp(value / 1000, timezone.utc)
    elif isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return value.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def millis(value) -> int:
    if isinstance(value, (int, float)):
        return int(value)
    return int(datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp() * 1000)


def date_text(ts, session=None, ref=None) -> str:
    when = datetime.fromtimestamp(millis(ts) / 1000, timezone.utc).astimezone(EASTERN)
    parts = [when.strftime("%Y-%m-%d %H:%M %Z")]
    if session:
        parts.append(session)
    if ref and "#" in ref:
        parts.append("turn " + ref.split("#", 1)[1].split("¶", 1)[0][:8])
    return ", ".join(parts)


def load_modes(cfg_or_room=None, *, room=None) -> dict:
    """Read Desk modes strictly from Unit 8's Room.desk_modes() facade; refuse desk_modes_unreadable loudly."""
    if room is None and hasattr(cfg_or_room, "desk_modes") and callable(cfg_or_room.desk_modes):
        room = cfg_or_room
    owned = None
    if room is None:
        try:
            from engine.room import Room
            store_path = cfg_or_room.get("engine_store_path") if isinstance(cfg_or_room, dict) else None
            room = owned = Room.open(store_path)
        except Exception as exc:
            raise DeskModesUnreadable(f"desk_modes_unreadable: {type(exc).__name__}: {exc}") from exc
    try:
        modes: dict = {"default": None, "programs": {}}
        cursor = None
        while True:
            try:
                page = room.desk_modes(limit=200, cursor=cursor)
            except Exception as exc:
                raise DeskModesUnreadable(f"desk_modes_unreadable: {type(exc).__name__}: {exc}") from exc
            if not isinstance(page, dict) or page.get("ok") is False or page.get("error"):
                err = page.get("error") if isinstance(page, dict) else page
                raise DeskModesUnreadable(f"desk_modes_unreadable: {err}")
            for row in page.get("items") or ():
                if not isinstance(row, dict) or not isinstance(row.get("scope"), str):
                    raise DeskModesUnreadable("desk_modes_unreadable: malformed desk_modes row")
                bar = row.get("bar")
                if not isinstance(bar, list):
                    raise DeskModesUnreadable(f"desk_modes_unreadable: invalid bar for scope {row['scope']!r}")
                entry = {
                    "bar": list(bar),
                    "grill": row.get("grill_mode"),
                }
                if row["scope"] == "default":
                    modes["default"] = entry
                else:
                    modes["programs"][row["scope"]] = entry
            if not page.get("has_more"):
                break
            nxt = page.get("next_cursor")
            if not nxt or nxt == cursor:
                raise DeskModesUnreadable("desk_modes_unreadable: cursor did not advance")
            cursor = nxt
        if modes["default"] is None:
            raise DeskModesUnreadable("desk_modes_unreadable: missing 'default' scope")
        return modes
    finally:
        if owned is not None:
            owned.store.close()


def mode_for(modes, program=None) -> dict:
    if not isinstance(modes, dict) or not isinstance(modes.get("default"), dict):
        raise DeskModesUnreadable("desk_modes_unreadable: modes missing 'default' scope")
    default = dict(modes["default"])
    return {**default, **((modes.get("programs") or {}).get(program) or {})}


def validate_draft(draft) -> list[str]:
    """Validate named draft fields, including the optional integer attention signal; preserve unknown fields."""
    if not isinstance(draft, dict):
        return ["draft must be a YAML mapping"]
    reasons = []
    for key in ("item", "outcome", "title", "question", "waiting", "gate1", "undoable", "ruling", "notes"):
        if key not in draft:
            reasons.append(f"missing draft field: {key}")
    if draft.get("outcome") not in OUTCOMES:
        reasons.append("outcome must be settled, going-ahead, decided, to-dan, to-manager, parked or returned")
    if "show_dan" in draft and type(draft["show_dan"]) is not bool:
        reasons.append("show_dan must be true or false")
    if "attention" in draft and (type(draft["attention"]) is not int or draft["attention"] not in (1, 2, 3)):
        reasons.append("attention must be an integer 1, 2 or 3")
    gate = draft.get("gate1") or {}
    if not isinstance(gate, dict):
        reasons.append("gate1 must be a mapping")
    else:
        for key in ("hard_to_reverse", "surprising_without_context", "real_tradeoff"):
            if type(gate.get(key)) is not bool:
                reasons.append(f"gate1.{key} must be true or false")
        if not gate.get("why"):
            reasons.append("gate1.why is required")
    if type(draft.get("undoable")) is not bool:
        reasons.append("undoable must be true or false")
    if not isinstance(draft.get("waiting"), dict):
        reasons.append("waiting must be a mapping")
    if not isinstance(draft.get("notes"), list):
        reasons.append("notes must be a list")
    else:
        for pos, note in enumerate(draft["notes"], 1):
            if not isinstance(note, dict):
                reasons.append(f"note {pos} must be a mapping")
                continue
            for key in ("n", "basis", "load_bearing", "q", "a"):
                if key not in note:
                    reasons.append(f"note {pos}: missing {key}")
            if note.get("basis") not in ("quoted", "fact", "inferred"):
                reasons.append(f"note {pos}: basis must be quoted, fact or inferred")
            if note.get("basis") == "quoted":
                for key in ("ref", "quote"):
                    if not note.get(key):
                        reasons.append(f"note {pos}: quoted note requires {key}")
            if type(note.get("load_bearing")) is not bool:
                reasons.append(f"note {pos}: load_bearing must be true or false")
    return reasons


# @beacon[
#   id=opc-memory@desk_attention,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=The injected attention signal only for information routed to the Manager defaulting to ordinary; a later judge may consult Docket global state for high-attention infos or open questions as a feedback loop to tune with care not built now.,
# ]
def desk_attention(draft, item, evaluation) -> int | None:
    """Rank information, never request a decision; a future Docket-aware feedback loop needs careful tuning."""
    outcome = draft["outcome"]
    if outcome == "to-manager" or draft.get("show_dan") is True and outcome not in CARDS:
        return draft.get("attention", 1)
    return None


@dataclass
class Evaluation:
    allowed: bool = False
    reasons: list[str] = field(default_factory=list)
    bar: list[int] = field(default_factory=list)
    bar_met: bool = False
    rests_on: list[dict] = field(default_factory=list)
    notes: list[dict] = field(default_factory=list)
    grill_mode: str = "auto"


# @beacon[
#   id=opc-memory@resolve_quote,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Resolves exact cited spans and grants L1 only after class-aware location in Dan's said words; a neighbouring said ref never authenticates pasted agent text.,
# ]
def resolve_quote(note, store, bar, *, now_ms, fresh_days=30) -> dict:
    """Resolve source exactness separately from class-aware authority and never use case law."""
    ref, text = note["ref"], note["quote"]
    if ref.startswith(("ruling:", "note:")):
        return {"error": "a ruling may never rest on another ruling"}
    row = store.chunk_by_ref(ref)
    if row is None:
        return {"error": f"ref is not in the index: {ref}"}
    level = int(row["level"])
    if level == 5 or row.get("class") in ("ruling", "note"):
        return {"error": "a ruling may never rest on another ruling"}
    if not quote.check(text, store.doc_text(ref)):
        return {"error": f"quotation did not verify against {ref}"}
    original = (quote.find(store, text, source_ref=ref, classes=("said",))
                if level == 1 and row.get("class") != "relayed"
                else quote.find(store, text, classes=("said",)))
    meta = row.get("meta") or {}
    effective = level
    claim_ok = True
    if level == 1:
        effective = 1 if original.found else 3
    elif level in (2, 3, 6):
        effective = 1 if original.found else level
    elif level == 4:
        claim_ok = (row.get("adjudication_state") == "active" and not meta.get("unverified")
                    and not (meta.get("holds_until") and millis(meta["holds_until"]) < now_ms))
        # Declared quote metadata alone is not evidence that Dan said these words.
        effective = 1 if claim_ok and original.found else 4
    ts = original.turn_ts if original.found and effective == 1 else row["event_ts"]
    undated = (original.turn_ts is None if original.found and effective == 1
               else bool(meta.get("date_unknown")))
    age = None if undated else max(0, (now_ms - millis(ts)) / 86400000)
    current = (age is None or age <= fresh_days) and claim_ok
    citation = original.ref if original.found and effective == 1 else ref
    session = original.session if original.found and effective == 1 else row.get("session")
    return {"ref": ref, "level": level, "effective_level": effective,
            "climbs_to": original.ref if original.found and effective == 1 and original.ref != ref else None,
            "said_at": None if undated else iso(ts), "age_days": None if age is None else round(age, 4),
            "current": current, "verified": True,
            "at_bar": effective in bar, "citation": citation, "session": session,
            "date_text": ("date unknown · ref " + citation) if undated else date_text(ts, session, citation),
            "class": row.get("class"),
            "lead": original.lead, "stale": not claim_ok}


# @beacon[
#   id=opc-memory@desk_evaluate,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Checks every cited quotation and computes effective levels freshness the program bar rests_on and the exact outcome rules; refuses case law, settled drafts without current load-bearing words at the bar, anything but to-dan when all three gate-1 answers are true, and decided or to-manager drafts without their ruling (and to-manager's recommendation). A decided draft, the Desk's own call as the Manager, needs no words at the bar.,
# ]
def evaluate(draft, store, modes) -> Evaluation:
    """Compute §8.4; no model-supplied bar, bar_met or rests_on is trusted. ``decided`` is the Desk's own call in
    the Manager's place: it claims no words of Dan's, so it needs none at the bar; its quotations are still checked."""
    result = Evaluation(reasons=validate_draft(draft))
    if result.reasons:
        return result
    program = draft.get("program")
    if isinstance(draft.get("item"), dict):
        program = draft["item"].get("program", program)
    mode = mode_for(modes, program)
    result.bar, result.grill_mode = list(mode["bar"]), mode["grill"]
    now = modes.get("now_ms", int(time.time() * 1000))
    facts, quoted = [], []
    for note in deepcopy(draft["notes"]):
        result.notes.append(note)
        if note["basis"] == "quoted":
            evidence = resolve_quote(note, store, result.bar, now_ms=now, fresh_days=modes.get("fresh_days", 30))
            if evidence.get("error"):
                result.reasons.append(f"note {note['n']}: {evidence['error']}")
                continue
            note.update(level=evidence["effective_level"], date_text=evidence["date_text"])
            if evidence["climbs_to"]:
                note["ref"] = evidence["citation"]
            if note["load_bearing"]:
                quoted.append(evidence)
                result.rests_on.append({k: evidence[k] for k in (
                    "ref", "level", "effective_level", "climbs_to", "said_at", "age_days", "current", "verified")})
        elif note["load_bearing"]:
            facts.append(note)
            if note["basis"] == "fact" and note.get("pointer"):
                result.rests_on.append({"ref": "fact:" + note["pointer"], "level": None,
                                       "verified": False, "current": True})
    result.bar_met = bool(quoted) and all(e["verified"] and e["at_bar"] and e["current"] for e in quoted)
    outcome = draft["outcome"]
    if all(draft["gate1"][key] for key in ("hard_to_reverse", "surprising_without_context", "real_tradeoff")):
        if outcome != "to-dan":
            result.reasons.append("all three gate1 answers are true: outcome must be to-dan")
    if outcome == "settled":
        for note in facts:
            if note["basis"] != "fact" or not note.get("pointer"):
                result.reasons.append(f"note {note['n']}: settled requires a fact with pointer or a verified quotation")
        for evidence in quoted:
            if not evidence["at_bar"] or not evidence["current"]:
                result.reasons.append(f"{evidence['ref']}: settled requires verified current words at the bar")
        if not any(e["at_bar"] for e in quoted):
            result.reasons.append("settled requires at least one load-bearing quotation at the bar")
    if outcome == "going-ahead" and not draft["undoable"]:
        result.reasons.append("going-ahead requires undoable: true")
    if outcome == "to-dan" and (not draft.get("ruling") or not draft.get("recommend")):
        result.reasons.append("to-dan requires the open question in ruling and a recommended answer")
    if outcome == "returned" and not draft.get("ruling"):
        result.reasons.append("returned requires a message in ruling")
    if outcome == "decided" and not draft.get("ruling"):
        result.reasons.append("decided requires the decision in ruling")
    if outcome == "to-manager" and (not draft.get("ruling") or not draft.get("recommend")):
        result.reasons.append("to-manager requires the matter in ruling and a recommendation for the Manager")
    result.allowed = not result.reasons
    return result


def build_ruling(draft, evaluation, item, *, ruling_id, desk, run, session, now=None, to=None, label=None) -> dict:
    """The script-owned fields replace any draft values with the same names."""
    at = iso(now)
    return {**deepcopy(draft), "id": ruling_id, "level": 5, "state": "active", "item": {
        "ref": item["ref"], "inbox_n": item.get("inbox_n"), "program": item.get("program"),
        "from": item.get("sender"), "asked_at": item.get("at")},
        "bar": evaluation.bar, "bar_met": evaluation.bar_met, "rests_on": evaluation.rests_on,
        "notes": evaluation.notes, "see_also": draft.get("see_also", []),
        "grill": {"used": False, "proxy_session": None, "rounds": 0,
                  **(draft.get("grill") or {}), "mode": evaluation.grill_mode},
        "sent": {"state": "sending" if draft["outcome"] in (*TO_PROGRAM, "to-manager") else "none",
                 "at": at, "to": to, "label": label, "via": "desk-voice"},
        "fate": {"answered_by": None, "confirmed_by": None, "overruled_by": None, "wiped": None, "note": None},
        "written": {"by": "desk " + session, "desk": desk, "run": run, "at": at}}


OPENINGS = {
    "settled": "A proxy ruling for Dan, by the Desk. Not Dan. Level 5.",
    "going-ahead": "Going ahead, provisional: a proxy ruling for Dan, by the Desk. Not Dan. Level 5.",
    "decided": "Decided by the Desk, acting as the Manager. Not Dan. Level 5.",
    "to-dan": "A card for Dan: the question waits on him. Not Dan. Level 5.",
    "parked": "Parked by the Desk: nothing was sent. Not Dan. Level 5.",
    "returned": "Returned by the Desk (not Dan):",
    "to-manager": "Passed up to the Manager by the Desk, at its discretion. Not Dan. Level 5.",
}
LEVELS = {1: "Dan's own words", 2: "the Manager's Anchor Points", 3: "program records",
          4: "claims", 5: "Desk rulings", 6: "Dan's Anchor Docks"}
STATE_LABELS = {"answered": "Answered", "confirmed": "Confirmed", "overruled": "Overruled", "wiped": "Wiped"}


def desk_mark(ruling) -> str:
    """✋ only on the card that is Dan's to decide now; every decided, settled or done ruling is information."""
    return "✋" if ruling.get("outcome") == "to-dan" and ruling.get("state") == "active" else "ℹ️"


def _one_line(value, fallback="none") -> str:
    """One identity header's value with newlines flattened; never Python None."""
    text = " ".join(str(value).split()) if value is not None else ""
    return text or fallback


def _yes(value) -> str:
    """A gate answer as the card shows it; anything but a real boolean is not stated."""
    return "yes" if value is True else "no" if value is False else "not stated"


def _when(value):
    """A stored time as the card's Eastern clock text, or None when the record has none."""
    if value in (None, ""):
        return None
    try:
        return date_text(value)
    except (TypeError, ValueError, OSError):
        return " ".join(str(value).split()) or None


def _level_of(entry):
    """The level of one rests_on entry: its effective level first, then its source, as the View card reads it."""
    entry = entry if isinstance(entry, dict) else {}
    for key in ("effective_level", "level"):
        if type(entry.get(key)) is int:
            return entry[key]
    return None


def level_summary(ruling) -> dict:
    """What a ruling rests on, by level, from its record alone: each rests_on entry at its effective level (a source
    that climbed to Dan's words counts as L1), a level-less one as a fact; with no rests_on, its load-bearing quoted
    notes. kind is dan (some L1), lower (quoted words, none at L1), facts (level-less entries only) or none."""
    rests = [r for r in (ruling.get("rests_on") or []) if isinstance(r, dict)]
    notes = [n for n in (ruling.get("notes") or [])
             if isinstance(n, dict) and n.get("basis") == "quoted" and n.get("load_bearing")
             and type(n.get("level")) is int]
    sources = [_level_of(r) for r in rests] if rests else [n["level"] for n in notes]
    levels, facts, quoted, top = {}, 0, 0, None
    for level in sources:
        if level is None:
            facts += 1
            continue
        levels[level] = levels.get(level, 0) + 1
        quoted += 1
        top = level if top is None or level < top else top
    kind = "dan" if top == 1 else "lower" if quoted else "facts" if facts else "none"
    return {"levels": levels, "facts": facts, "quoted": quoted, "kind": kind, "top": top}


def rests_text(ruling) -> str:
    """The card's 'rests on' line: each level with its count, facts without a level, and none of Dan's own words."""
    summary = level_summary(ruling)
    if summary["kind"] == "none":
        return "nothing recorded"
    bits = [f"L{level} {LEVELS.get(level, 'level ' + str(level))} ×{count}"
            for level, count in sorted(summary["levels"].items())]
    if summary["facts"]:
        bits.append(f"fact ×{summary['facts']}")
    text = " · ".join(bits)
    if summary["kind"] != "dan" and summary["quoted"]:
        text += " · none of Dan's own words"
    return text


def bar_text(ruling) -> str:
    """The card's bar line, and whether the ruling met it; no bar_met on the record makes no claim."""
    bar = ruling.get("bar")
    if not isinstance(bar, list) or not bar:
        return "none set"
    text = "L" + "+L".join(str(value) for value in bar)
    if ruling.get("bar_met") is True:
        return text + " · met ✓"
    if ruling.get("bar_met") is False:
        return text + " · not met"
    return text


def _evidence_rows(ruling) -> list[dict]:
    """Each grill note with the rests_on entry it names (the same ref, or the ref it climbed from; a fact's pointer),
    then every rests_on entry no note names, so none is lost — the View card's own order."""
    rests = [r for r in (ruling.get("rests_on") or []) if isinstance(r, dict)]
    used, rows = set(), []
    for note in ruling.get("notes") or []:
        if not isinstance(note, dict):
            continue
        match = None
        if note.get("basis") == "quoted" and note.get("load_bearing"):
            match = next((k for k, r in enumerate(rests) if k not in used and r.get("ref")
                          and (r.get("ref") == note.get("ref") or r.get("climbs_to") == note.get("ref"))), None)
        elif note.get("basis") == "fact" and note.get("load_bearing") and note.get("pointer"):
            match = next((k for k, r in enumerate(rests) if k not in used
                          and r.get("ref") == "fact:" + str(note["pointer"])), None)
        if match is not None:
            used.add(match)
        level = note["level"] if note.get("basis") == "quoted" and type(note.get("level")) is int else None
        rows.append({"note": note, "rests": rests[match] if match is not None else None, "level": level})
    for k, entry in enumerate(rests):
        if k not in used:
            rows.append({"note": None, "rests": entry, "level": _level_of(entry)})
    return rows


def _note_lines(row, number) -> list[str]:
    """One grill note whole, as the card's fold shows it: basis, level (and where it climbed from), load-bearing,
    verified, currency, question, answer, the quotation or the pointer, and its date text and ref."""
    note, rests, level = row["note"], row["rests"] or {}, row["level"]
    if note is None:
        label = f"L{level} {LEVELS.get(level, 'level ' + str(level))}" if level is not None else "fact"
        bits = [label] + (["✓ verified"] if rests.get("verified") is True else []) + (
            ["not current"] if rests.get("current") is False else [])
        if rests.get("said_at"):
            bits.append("said " + str(_when(rests["said_at"])))
        return [f"{number}. " + " · ".join(bits + ["ref " + str(rests.get("ref") or "unstated")])]
    labels = [str(note.get("basis") or "note")]
    if note.get("basis") == "quoted" and level is not None:
        badge = f"L{level} {LEVELS.get(level, 'level ' + str(level))}"
        source = rests["level"] if type(rests.get("level")) is int else None
        if source is not None and source != level:
            badge = f"L{source} → L{level} {LEVELS.get(level, '')}".rstrip()
        labels.append(badge)
    if note.get("load_bearing"):
        labels.append("load-bearing")
    if rests.get("verified") is True:
        labels.append("✓ verified")
    if rests.get("current") is False:
        labels.append("not current")
    if rests.get("said_at") and note.get("basis") != "fact":
        labels.append("said " + str(_when(rests["said_at"])))
    lines = [f"{number}. " + " · ".join(labels)]
    if note.get("q"):
        lines.append("   Q: " + str(note["q"]))
    if note.get("a"):
        lines.append("   A: " + str(note["a"]))
    if note.get("quote"):
        lines.append("   “" + str(note["quote"]) + "”")
    where = []
    if note.get("basis") == "fact" and note.get("pointer"):
        where.append("pointer " + str(note["pointer"]))
        if note.get("checked_at"):
            where.append("read " + str(note["checked_at"]))
    elif note.get("date_text"):
        where.append(str(note["date_text"]))
    if note.get("ref"):
        where.append("ref " + str(note["ref"]))
    if where:
        lines.append("   " + " · ".join(where))
    return lines


# @beacon[
#   id=opc-memory@render_ruling_record,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=ONE stamped text renderer for pass-ups, run notices, and desk explain: stable identity headers with optional Attention line, honest Sent line (real state, M-id, returned_why, not known, recorded disposition, preserving to-dan and legacy pre-C7 format), and the whole ruling and evidence record; cuts only at a named line when room is bounded.,
# ]
def render_ruling_record(ruling, *, room=None):
    """The shared ruling text for a pass-up and for every ruling in the run's notice: the whole record in its own
    stamps, with an Attention header only when recorded. ``room`` asks it to fit that many characters; over it the record is cut at a line boundary and one named
    cut line says so (None when not even its identity headers and that line fit)."""
    rid = str(ruling.get("id") or "DR-unknown")
    item = ruling.get("item") if isinstance(ruling.get("item"), dict) else {}
    outcome, state = ruling.get("outcome"), ruling.get("state")
    written = ruling.get("written") if isinstance(ruling.get("written"), dict) else {}
    sent = ruling.get("sent") if isinstance(ruling.get("sent"), dict) else {}
    lines = [f"[desk:{rid}] {desk_mark(ruling)} {OPENINGS.get(outcome, OPENINGS['settled'])}"]
    lines.append(f"Title: {_one_line(ruling.get('title') or ruling.get('question') or rid, '(no title)')}")
    lines.append(f"Program: {_one_line(item.get('program'), 'none')}")
    lines.append(f"Outcome: {_one_line(outcome, 'none')}")
    lines.append(f"State: {_one_line(state, 'none')}")
    if "attention" in ruling:
        value = ruling["attention"]
        label = {1: "ordinary", 2: "worth a look", 3: "high"}.get(value) if type(value) is int else None
        lines.append(f"Attention: {value}" + (f" ({label})" if label else ""))
    lines.append(f"ID: {rid}")
    lines.append("L5 · a proxy ruling · Not Dan")
    if item.get("from"):
        lines.append(f"From: {_one_line(item.get('from'))}")
    ruled = [f"Ruled: {_when(written.get('at')) or 'not recorded'}"]
    ruled += [str(written[key]) for key in ("desk", "run") if written.get(key)]
    lines.append(" · ".join(ruled))
    asked = [f"Asked: {_when(item.get('asked_at')) or 'not recorded'}"]
    if item.get("ref"):
        asked.append("item " + str(item["ref"]))
    lines.append(" · ".join(asked))
    if sent.get("state") in (None, "none"):
        if outcome == "to-dan":
            lines.append("Sent: not sent, a card for Dan")
        elif ruling.get("deliver") == "recorded":
            if ruling.get("found_answer_id") is not None:
                lines.append(
                    f"Sent: recorded (existing answer M-{ruling['found_answer_id']}; no Desk message sent)"
                )
            else:
                lines.append("Sent: recorded (no message sent)")
        else:
            lines.append("Sent: not sent")
    else:
        at = _when(sent.get("at"))
        state_label = (
            f"{sent['state']} ({sent['returned_why']})"
            if sent.get("state") == "returned" and sent.get("returned_why")
            else str(sent["state"])
        )
        mid_part = f" M-{sent['message_id']}" if sent.get("message_id") is not None else ""
        lines.append(
            "Sent: "
            + (at + " " if at else "")
            + f"({state_label}){mid_part}"
            + (" → " + str(sent["to"]) if sent.get("to") else "")
        )
    lines.append("Question: " + (str(ruling["question"]).strip() if ruling.get("question") else "not stated"))
    lines.append("Ruling:\n" + (str(ruling["ruling"]).strip() if ruling.get("ruling") else "(no ruling text)"))
    lines.append("Recommended: " + (str(ruling["recommend"]).strip() if ruling.get("recommend") else "none given"))
    lines.append("Rests on: " + rests_text(ruling))
    lines.append("Bar: " + bar_text(ruling))
    waiting = ruling.get("waiting") if isinstance(ruling.get("waiting"), dict) else {}
    lines.append("Waiting: " + (str(waiting["what"]) if waiting.get("what") else "nothing stated")
                 + (" (critical)" if waiting.get("critical") else ""))
    gate = ruling.get("gate1") if isinstance(ruling.get("gate1"), dict) else None
    if gate:
        lines.append("Gate: hard to reverse " + _yes(gate.get("hard_to_reverse"))
                     + " · surprising without context " + _yes(gate.get("surprising_without_context"))
                     + " · a real trade-off " + _yes(gate.get("real_tradeoff"))
                     + (" — " + str(gate["why"]) if gate.get("why") else ""))
    fate = ruling.get("fate") if isinstance(ruling.get("fate"), dict) else {}
    if state in STATE_LABELS:
        bits = ["Fate: " + STATE_LABELS[state]]
        mark = fate.get("wiped" if state == "wiped" else state + "_by")
        if mark:
            bits.append(_when(mark) or " ".join(str(mark).split()))
        if fate.get("note"):
            bits.append(str(fate["note"]))
        lines.append(" · ".join(bits))
    else:
        lines.append("Fate: none yet")
    rows = _evidence_rows(ruling)
    if outcome == "going-ahead":
        lines.append("Dan has been asked whether this still holds; if he says otherwise you will hear.")
    if outcome == "to-manager":
        lines.append("Dan sees this either way, even if you act on it.")
        lines.append(f"When done: oc.sh desk close {rid} --note-file F")
    if rows:
        lines.append(f"Grill notes ({len(rows)}):")
        for number, row in enumerate(rows, 1):
            lines.extend(_note_lines(row, number))
    else:
        lines.append("Grill notes: none")
    close = f"[/desk:{rid}]"
    whole = "\n".join([*lines, close])
    if room is None or len(whole) <= room:
        return whole
    if room <= 0:
        return None
    cut = (f"✂️ Cut to fit {room:,} characters: {rid} reads whole in oc.sh desk history --json "
           f"· oc.sh desk cards --open")
    # The ruling's own text is the one unbounded field: cut it first, at a word, so every field and instruction
    # after it (the recommendation, the close hint, the evidence) still travels. Never silently: the cut line names it.
    at = next(index for index, line in enumerate(lines) if line.startswith("Ruling:\n"))
    over = len(whole) - room + len(cut) + 1
    if len(lines[at]) - over >= len("Ruling:\n") + 20:
        target = len(lines[at]) - over
        trimmed = lines[at][:target - 1].rstrip()
        lines = [*lines[:at], (trimmed[:trimmed.rfind(" ")] if trimmed.rfind(" ") > target // 2 else trimmed) + "…",
                 cut, *lines[at + 1:]]
        return "\n".join([*lines, close])
    # A record whose other fields alone are too long: keep a prefix that still carries the identity headers, then the
    # fields it can and one named line for the rest.
    budget = room - len(cut) - 1 - len(close) - 1
    kept, used = [], 0
    for line in lines:
        cost = len(line) + (1 if kept else 0)
        if used + cost <= budget:
            kept.append(line)
            used += cost
            continue
        left = budget - used - (1 if kept else 0)
        if left > 20:
            trimmed = line[:left - 1].rstrip()
            space = trimmed.rfind(" ")
            kept.append((trimmed[:space] if space > left // 3 else trimmed) + "…")
        break
    if len(kept) < 5:   # not even the opening and the four identity headers: the caller names it instead
        return None
    return "\n".join([*kept, cut, close])


def compose_message(ruling) -> str:
    """Compose the stamped body only; oc_steer supplies its sender head. A to-manager message goes to the primary and
    is the whole ruling record from the shared renderer, inside oc_steer.DESK_CAP (the Desk's only bound there): over
    it, a named cut line says so and the whole record reads in `oc.sh desk cards --open`/`oc.sh desk history --json`.
    A program-directed message keeps its short ruling shape. No generated routine overrule invitation is added:
    show_dan is a visibility flag, not a judgment that Dan should reconsider the decision."""
    rid, outcome = ruling["id"], ruling["outcome"]
    opening = OPENINGS.get(outcome, OPENINGS["settled"])
    if outcome == "to-manager":
        from oc_steer import DESK_CAP   # the one number on the Desk's route to the primary, never a copy
        message = render_ruling_record(ruling, room=DESK_CAP)
        return message if message is not None else (
            f"[desk:{rid}] {opening}\n✂️ Cut to fit {DESK_CAP:,} characters: {rid} reads whole in "
            f"oc.sh desk history --json\n[/desk:{rid}]")
    lines = [f"[desk:{rid}] {opening}", ruling["ruling"]]
    for note in ruling.get("notes", []):
        if note["basis"] == "quoted" and note.get("load_bearing"):
            who = "Dan's words" if note.get("level") == 1 else f"level {note.get('level')} words"
            lines.append(f'Rests on {who} of {note.get("date_text", "")}: "{note["quote"]}"')
    if outcome == "going-ahead":
        lines.append("Dan has been asked whether this still holds; if he says otherwise you will hear.")
    lines.append(f"[/desk:{rid}]")
    return "\n".join(lines)


def batch_from_inbox(batch, events) -> dict:
    """Use the last batched event (else composed), preserving item order."""
    selected = [e for e in events if e.get("batch") == batch and e.get("event") == "batched"]
    if not selected:
        selected = [e for e in events if e.get("batch") == batch and e.get("event") == "composed"]
    if not selected:
        raise formats.FormatError(f"no batch {batch} in the inbox log; pass --batch-file")
    event, items = selected[-1], []
    for pos, number in enumerate(event["items"], 1):
        incoming = [e for e in events if e.get("event") == "in" and e.get("n") == number]
        if not incoming:
            raise formats.FormatError(f"batch {batch}: no in event for item {number}")
        item = {k: v for k, v in incoming[-1].items() if k not in ("event", "n")}
        held = [e for e in events if e.get("n") == number and e.get("event") in ("held", "urgent")]
        if held:
            item.update(summary=held[-1].get("summary", held[-1].get("text")),
                        recommends=held[-1].get("recommends"), urgent=held[-1]["event"] == "urgent")
        if isinstance(item.get("at"), (int, float)):
            item["at"] = iso(item["at"] * 1000)
        items.append({**item, "ref": f"{batch}.{pos}", "inbox_n": number})
    made = event.get("at")
    return formats.validate_desk_batch({"format": "desk-batch/1", "batch": batch, "source": "inbox",
        "made_at": iso(made * 1000) if isinstance(made, (int, float)) else made, "items": items})


def card_text(ruling) -> str:
    """Render the ruling card with a literal file/stdin closing-note hint."""
    item = ruling["item"]
    if ruling.get("outcome") == "to-manager":
        lines = [f"{ruling['id']} · for the Manager, passed up by the Desk · {ruling['question']}",
                 f"Program: {item.get('program') or item.get('from') or 'none'}",
                 f"Waiting: {ruling.get('waiting', {}).get('what', 'not stated')}", str(ruling["ruling"]).strip(),
                 "What the Desk found:"]
        lines += [formats.render_grill_note(n) for n in ruling.get("notes", [])]
        lines += [f"Recommended to the Manager: {ruling.get('recommend')}",
                  "Dan sees this either way, even if the Manager acts on it. "
                   f"When done: oc.sh desk close {ruling['id']} --note-file F"]
        return "\n".join(lines)
    lines = [f"{ruling['id']} · {ruling['question']}", f"Program: {item.get('program') or item.get('from') or 'none'}",
             f"Waiting: {ruling.get('waiting', {}).get('what', 'not stated')}", "His words so far and settled premises:"]
    lines += [formats.render_grill_note(n) for n in ruling.get("notes", [])]
    lines += [f"Recommended: {ruling.get('recommend') or ruling['ruling']} (yes accepts).",
              "answer: tell the Manager; it relays your words to the program as today"]
    return "\n".join(lines)


def _fit_notice(rows, budget, cap) -> str:
    """The notice's body within budget: whole rulings first. Over it, a ruling that does not fit is cut by the shared
    renderer with its own named line, every later one is named as omitted, and one last line names them all and where
    each reads whole. Rows are {"id": the ruling's id or None, "text", "ruling"}; nothing is cropped silently."""
    whole = "\n\n".join(row["text"] for row in rows)
    if len(whole) <= budget:
        return whole
    cut_line, kept = "", []
    for _ in range(len(rows) + 3):
        room = budget - (len(cut_line) + 2 if cut_line else 0)
        kept, used, truncated, omitted, stopped = [], 0, None, [], False
        for row in rows:
            if stopped:
                if rid := row["id"]:
                    omitted.append(rid)
                continue
            sep = 2 if kept else 0
            if used + sep + len(row["text"]) <= room:
                kept.append(row["text"])
                used += sep + len(row["text"])
                continue
            if row["id"] and row["ruling"] is not None:
                trimmed = render_ruling_record(row["ruling"], room=room - used - sep)
                if trimmed is not None:
                    kept.append(trimmed)
                    used += sep + len(trimmed)
                    truncated = row["id"]
                else:
                    omitted.append(row["id"])
            stopped = True
        named = ([truncated + " cut short"] if truncated else []) + [rid + " omitted" for rid in omitted]
        line = (f"✂️ Cut at {cap:,} characters: {', '.join(named)}. Each reads whole in "
                f"oc.sh desk history --json · oc.sh desk cards --open") if named else ""
        if line == cut_line:
            break
        cut_line = line
    return "\n\n".join(kept + ([cut_line] if cut_line else []))


def card_notice(run, cards, settled=0, shown=()) -> str:
    """One Manager notice per run, at most oc_steer.DESK_CAP characters (the Desk's bound to the primary):
    the run's cards for Dan, then what the Desk did itself that Dan should see (show_dan), each ruling whole
    from the same renderer as a pass-up and wrapped in its own [desk:DR-…] stamps. Over that bound whole rulings are
    kept first; a ruling cut short or left out is named with where it reads whole, and nothing is cropped silently."""
    from oc_steer import DESK_CAP   # the one number on the Desk's route to the primary, never a copy
    head = (f"🃏 From {run.get('desk') or 'the Desk'}, batch {run.get('batch')} "
            f"({settled} settled or decided without Dan):\n")
    tail = ("\nWhole cards: oc.sh desk cards --open · everything settled or decided without him: "
            "oc.sh desk settled --since 24h")
    rows = []   # the section lines and each ruling whole, in order
    if cards:
        rows.append({"id": None, "text": f"For Dan to decide ({len(cards)}):", "ruling": None})
        rows += [{"id": r["id"], "text": render_ruling_record(r), "ruling": r} for r in cards]
    if shown:
        rows.append({"id": None, "text": f"Done by the Desk; Dan should see ({len(shown)}):", "ruling": None})
        rows += [{"id": r["id"], "text": render_ruling_record(r), "ruling": r} for r in shown]
    return head + _fit_notice(rows, DESK_CAP - len(head) - len(tail), DESK_CAP) + tail
