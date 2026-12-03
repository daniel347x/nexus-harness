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
DEFAULT_MODES = {"default": {"bar": [1, 2], "grill": "auto"}, "programs": {}}
EASTERN = ZoneInfo("America/New_York")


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


def load_modes(nexus_path) -> dict:
    path = Path(nexus_path) / "memory/desk-modes.yaml"
    return formats.read_modes(path.read_text(encoding="utf-8")) if path.exists() else deepcopy(DEFAULT_MODES)


def mode_for(modes, program=None) -> dict:
    default = {**DEFAULT_MODES["default"], **(modes.get("default") or {})}
    return {**default, **((modes.get("programs") or {}).get(program) or {})}


def validate_draft(draft) -> list[str]:
    """Validate the named draft fields, preserving all unknown fields."""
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
        claim_ok = (row.get("state") == "active" and not meta.get("unverified")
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
    "returned": "Returned by the Desk (not Dan):",
    "to-manager": "Passed up to the Manager by the Desk, at its discretion. Not Dan. Level 5.",
}


def compose_message(ruling) -> str:
    """Compose the stamped body only; oc_steer supplies its sender head and tail. A to-manager message goes to the
    primary and stays within oc_steer.INBOX_CAP, the Desk's bound there: its whole text is the card
    (`oc.sh desk cards --open`). The closing hint takes its fate note through the shared file/stdin form."""
    rid, outcome = ruling["id"], ruling["outcome"]
    opening = OPENINGS.get(outcome, OPENINGS["settled"])
    if outcome == "to-manager":
        from oc_steer import INBOX_CAP   # the one number on the Desk's route to the primary, never a copy
        item = ruling.get("item") or {}
        tail = [f"Recommended: {ruling.get('recommend')}",
                "Dan sees this either way, even if you act on it.",
                f"From {item.get('from') or 'its sender'} on {item.get('program') or 'no program'} ({item.get('ref')}). "
                 f"Whole card: oc.sh desk cards --open · when done: oc.sh desk close {rid} --note-file F",
                f"[/desk:{rid}]"]
        head = f"[desk:{rid}] {opening}\n"
        room = INBOX_CAP - len(head) - len("\n".join(tail)) - 1
        matter = str(ruling["ruling"]).strip()
        if len(matter) > room:
            matter = matter[:max(0, room - 1)].rstrip() + "…"
        body = head + matter + "\n" + "\n".join(tail)
        return body if len(body) <= INBOX_CAP else body[:INBOX_CAP - len(tail[-1]) - 2] + "…\n" + tail[-1]
    lines = [f"[desk:{rid}] {opening}", ruling["ruling"]]
    for note in ruling.get("notes", []):
        if note["basis"] == "quoted" and note.get("load_bearing"):
            who = "Dan's words" if note.get("level") == 1 else f"level {note.get('level')} words"
            lines.append(f'Rests on {who} of {note.get("date_text", "")}: "{note["quote"]}"')
    if outcome == "going-ahead":
        lines.append("Dan has been asked whether this still holds; if he says otherwise you will hear.")
    if outcome != "returned":
        lines.append(f"Dan or the Manager may overrule it: oc.sh desk overrule {rid}.")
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


def card_notice(run, cards, settled=0, shown=()) -> str:
    """One Manager notice per run, at most oc_steer.INBOX_CAP characters (the Desk's bound to the primary, an inbox
    batch's): the run's cards for Dan, then what the Desk did itself that Dan should see (show_dan), each row whole.
    Over that bound it is cut, and its last line says so, naming each cut ruling and where it reads whole. A pointer,
    never a second card: whole cards are not cropped."""
    from oc_steer import INBOX_CAP   # the one number on the Desk's route to the primary, never a copy
    head = (f"🃏 From {run.get('desk') or 'the Desk'}, batch {run.get('batch')} "
            f"({settled} settled or decided without Dan):\n")
    tail = ("\nWhole cards: oc.sh desk cards --open · everything settled or decided without him: "
            "oc.sh desk settled --since 24h")
    rows = []   # (its ruling's id, None for a section line; the row)
    if cards:
        rows.append((None, f"For Dan to decide ({len(cards)}):"))
        rows += [(r["id"], f"· {r['id']} · {r['item'].get('program') or 'none'} {r['question']} "
                           f"Recommended: {r.get('recommend') or r['ruling']} (yes accepts).") for r in cards]
    if shown:
        rows.append((None, f"Done by the Desk; Dan should see ({len(shown)}):"))
        rows += [(r["id"], f"· {r['id']} · {r['item'].get('program') or 'none'} {r['question']} · {r['outcome']}: "
                           f"{' '.join(str(r.get('ruling') or '').split())}") for r in shown]
    budget = INBOX_CAP - len(head) - len(tail)
    body = "\n".join(row for _, row in rows)
    if len(body) > budget:   # a limit still, never a silent one
        line = "…\n✂️ Cut at {:,} characters: {}. Each reads whole in oc.sh desk history --json"
        keep = budget - len(line.format(INBOX_CAP, ", ".join(rid for rid, _ in rows if rid)))
        end, cut = -1, []
        for rid, row in rows:   # a row is cut unless it ends within the kept text
            end += len(row) + 1
            if rid and end > keep:
                cut.append(rid)
        body = body[:max(0, keep)] + line.format(INBOX_CAP, ", ".join(cut))
    return head + body + tail
