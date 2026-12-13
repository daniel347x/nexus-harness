"""The allocator's local cockpit and command front end.

Reads the look, never constructs a new look. The pools section belongs to
allocator_status; corrections and publication belong to allocator_statements.
Cross-gate imports are deliberately inside their callers.
"""
from __future__ import annotations

import argparse
import copy
import importlib
import json
import math
import os
from pathlib import Path
import re
import sys
import tempfile
import time
from datetime import datetime


def _directory():
    return Path(os.environ.get("OC_ALLOCATOR_STATE",
                               "~/.local/state/opencode-companion/allocator")).expanduser()


def _when(value):
    if value is None:
        return "time unknown"
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return value
    return datetime.fromtimestamp(value).astimezone().strftime("%a %d %b %H:%M %Z")


def _words(value):
    return str(value).replace("_", " ")


def _lines(value):
    return f"{value} {'line' if value in (1, '1') else 'lines'}"


def _local_times(text):
    """Project dated UTC display text locally; do not rewrite the saved look."""
    return re.sub(r"\b\d{4}-\d{2}-\d{2} \d{2}:\d{2}(?::\d{2})? UTC\b",
                  lambda m: _when(m[0].replace(" UTC", "+00:00")), text)


def _number(value):
    return "?" if value is None else f"{value:,.2f}".rstrip("0").rstrip(".")


def _figure(value, *, date=False):
    """A missing evidence label is unknown, never silently measured."""
    if not isinstance(value, dict):
        value = {"value": value, "label": "unmeasured"}
    mark = {"measured": "", "prior": "~", "unmeasured": "?"}.get(value.get("label"), "?")
    raw = value.get("value")
    if raw is None:
        return "?"
    return mark + (_when(raw) if date and raw is not None else _number(raw))


def _rows(value):
    if not value:
        return []
    return value if isinstance(value, list) else [value]


def _key(row):
    return str(row.get("key") or row.get("program") or "")


def _program_index(programs):
    rows = programs.get("programs", []) if isinstance(programs, dict) else programs
    if isinstance(rows, dict):
        return rows
    return {_key(row): row for row in rows or []}


def _name(key, index):
    row = index.get(str(key), {})
    return row.get("words") or row.get("title") or str(key) or "program not named"


def _seat_text(seat, name=None):
    """A generic role alias is not the model actually occupying that seat."""
    agent = seat.get("agent")
    text = (seat.get("seat") if agent and name and _words(agent).casefold() == _words(name).casefold()
            else agent) or seat.get("seat") or "seat not recorded"
    if seat.get("lines") is not None:
        text += f" ×{seat['lines']}"
    return text


def _cast_matches(seat, cast):
    """Compare model and thinking level first, using wrappers only when needed."""
    # An alias shared by two levels or models does not make them the same seat.
    return any(seat["seat"] == item["seat"] if seat.get("seat") and item.get("seat") else
               bool(seat.get("agent") and seat["agent"] == item.get("agent")) for item in cast)


# @beacon[
#   id=oc-allocator-cockpit@seats,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Shows only proven cast differences after normalizing role spellings and marks unqueued casts unread; one unknown note covers managed programs and why --all retains every selected seat.,
# ]
def _seats(row, compiled, *, all_seats=False):
    """Show proven changes or an honest unread cast, never an empty cast comparison."""
    if row.get("state") == "not_on_queue":
        return "cast not read"
    cast = compiled.get("cast", row.get("cast", []))
    differences, inventory, unknown = [], [], []
    unreadable = False
    norm = lambda role: " ".join(str(role).replace("_", " ").replace("-", " ").casefold().split())
    for role_local, selections in ((False, row.get("seats") or {}),
                                    (True, row.get("role_seats") or {})):
        for name, chosen in selections.items():
            ladder = (compiled.get("role_overrides", {}) if role_local else
                      compiled.get("ladders", {})).get(name, {})
            roles = [name] if role_local else ladder.get("roles", [])
            own_cast = [s for s in cast if norm(s.get("role") or s.get("seat_role")) in {norm(r) for r in roles}]
            if not own_cast and ladder.get("strict"):
                own_cast = ladder.get("seats", [])
            known_cast = [s for s in own_cast if s.get("agent") or
                          (s.get("seat") and s["seat"].partition("@")[0] not in ("None", "unknown"))]
            inventory.append(f"{_words(name)}: " + ", ".join(_seat_text(s, name) for s in _rows(chosen)))
            if not known_cast or len(known_cast) < len(own_cast):
                unknown.append(name)
                unreadable |= bool(own_cast)
                continue
            changed = [s for s in _rows(chosen) if not _cast_matches(s, known_cast)]
            if changed:
                differences.append(f"{_words(name)}: " + ", ".join(_seat_text(s, name) for s in changed))
    text = " and ".join(inventory if all_seats else differences)
    text = text or ("no proven seat changes" if unknown else "as written")
    if unknown:
        note = "cast comparison unavailable" + ("; some cast identities are unreadable" if unreadable else "")
        if not all_seats:
            target = json.dumps(_key(row)) if _key(row) else "PROGRAM"
            note += f"; selected seats: why {target} --all"
        text += f" ({note})"
    return text


def _finish(row):
    finish = row.get("finish") or {}
    if not finish:
        return "? not priced"
    label = finish.get("label", "unmeasured")
    return " – ".join(_figure({"value": finish.get(k), "label": label}, date=True)
                      for k in ("median", "p90"))


def _mode(allocation, state, index):
    if state.get("frozen") or allocation.get("mode") == "frozen":
        return "frozen"
    mode = state.get("mode", allocation.get("mode", "dry_run"))
    if mode == "acting":
        on = state.get("acting_on", [])
        if on in ("all", "*") or state.get("acting_all") or on == ["*"]:
            return "acting on all"
        return "acting on " + (", ".join(_name(k, index) for k in on) if on else
                                "no programs; all programs stay dry run")
    return "dry run"


def _lookback_seconds(key):
    """One projected lookback key ('h6', 'd1' or '6h') as seconds; no pattern match on the text."""
    text = str(key).strip().casefold()
    if len(text) > 1 and text[0] in "smhd" and text[1:].isdigit():
        text = text[1:] + text[0]
    from engine.alloc.models import parse_lookback
    return parse_lookback(text).duration_seconds


# @beacon[
#   id=oc-allocator-cockpit@landing_basis,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Names the recent burn lookbacks at the unchanged landing endpoints including ties and cash-day burn, reading each h/d key through the one typed Lookback model rather than a text pattern; missing provenance stays explicit.,
# ]
def _landing_basis(window, now=None):
    """Label line A's existing range, never substitute another projection."""
    lands = window.get("lands")
    pace = window.get("pace") or {}
    projections = pace.get("projected_percent_at_reset") or {}
    if not projections and pace.get("burn_per_day") and now is not None:
        from allocator_status import _lands
        source = {**window, "size": window.get("size", window.get("limit")),
                  "reset": window.get("reset", window.get("resets_at"))}
        if source.get("kind") == "cash_day":
            source.update(kind="cash", period="daily")
        projections = {}
        for key, burn in pace["burn_per_day"].items():
            point = _lands({**source, "pace": {"burn_per_day": {key: burn}}}, now)
            if point:
                projections[key] = point[0]
    known = []
    for key, value in projections.items():
        if not (isinstance(value, (float, int)) and not isinstance(value, bool) and math.isfinite(value)):
            continue
        try:
            seconds = _lookback_seconds(key)
        except (ValueError, TypeError):
            continue
        if seconds % 86400 == 0 and seconds >= 86400:
            count = seconds // 86400
            label = f"{count} {'day' if count == 1 else 'days'}"
        else:
            label = f"{seconds // 3600} h"
        known.append((seconds / 3600, label, value))
    if not lands or len(lands) != 2:
        return "burn lookbacks not recorded"
    ends = [" / ".join(label for _, label, value in sorted(known) if value == end) for end in lands]
    if not all(ends):
        return "burn lookbacks not recorded"
    return (ends[0] if lands[0] == lands[1] else " – ".join(ends)) + " burn"


def _landing_text(window, now=None):
    lands = window.get("lands")
    if not lands or any(value is None for value in lands):
        return "landing unknown"
    return ("–".join(_number(value) for value in lands) +
            f"% if recent burn continues ({_landing_basis(window, now)})")


def _since_reset_pace(window, now):
    """Format used divided by elapsed allowance hours with usage's units and words."""
    from allocator_windows import has_paced_line
    from oc_usage_api import pace_line
    if not has_paced_line(window):
        return None
    reset = window.get("resets_at", window.get("reset"))
    width = window.get("seconds", window.get("width"))
    used = window.get("used")
    if (any(not isinstance(v, (int, float)) or isinstance(v, bool) or not math.isfinite(v)
            for v in (reset, width, used, now)) or width <= 0 or not reset - width < now < reset):
        return "pace since reset not recorded"
    hours = (now - (reset - width)) / 3600
    fragment = pace_line({
        "unit": "percent" if window.get("unit") == "points" else window.get("unit"),
        "pace": {"burn_per_hour": {"h24": {"rate": used / hours, "measured_over_hours": hours}},
                 "estimated": (window.get("pace") or {}).get("estimated") or window.get("basis") == "estimate"},
    })
    return "since reset: " + fragment


def _pool_lines(report):
    from allocator_status import _window_text, render_status
    # Keep line A's readings and states; add landing provenance and since-reset pace.
    lines = render_status(report).splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("POOLS"))
    end = next(i for i, line in enumerate(lines) if line.startswith("PROGRAM BURN"))
    lines = lines[start:end]
    lines[0] = lines[0].replace("lands if nothing changes", "lands if recent burn continues")
    for account in report["accounts"]:
        for window in account["windows"]:
            if (not window["enabled"] or
                    (window["kind"] == "cash" and window["period"] == "lifetime")):
                continue
            labels = ([f"landing uses {_landing_basis(window, report['as_of'])}"]
                      if window.get("lands") else [])
            if pace := _since_reset_pace(window, report["as_of"]):
                labels.append(pace)
            if not labels:
                continue
            marker = "*" if window["id"] == account["binding"] else " "
            prefix = f"{account['id']}{marker} · {_window_text(window)}"
            for i, line in enumerate(lines):
                if line == prefix or line.startswith(prefix + " · "):
                    lines[i] += " · " + " · ".join(labels)
                    break
    return lines


def _recorded_pools(allocation):
    lines = ["POOLS · used · lands if recent burn continues · next reset · basis · state"]
    for pool in allocation.get("pools") or []:
        lands = pool.get("lands")
        landing = " – ".join(_number(v) for v in lands) + "%" if lands else "? not recorded"
        if lands and all(value is not None for value in lands):
            landing += f" ({pool.get('lands_basis') or 'burn lookbacks not recorded'})"
        landing += " · " + (pool.get("since_reset_pace") or "pace since reset not recorded")
        text = (f"{pool.get('account', 'account not recorded')} · {_number(pool.get('used'))}"
                f" · {landing} · {_when(pool.get('next_reset'))}"
                f" · {pool.get('basis', 'basis not recorded')} · {_words(pool.get('state', 'unknown'))}")
        if pool.get("binding"):
            text += f" · binding {pool['binding']}"
        if pool.get("reserve_per_day") is not None:
            text += f" · your {_number(pool['reserve_per_day'])} points a day held back"
        if pool.get("expiring"):
            text += f" · {pool['expiring']}"
        lines.append(text)
    if len(lines) == 1:
        lines.append("Pool readings not recorded in this look; status reads the current meters.")
    return lines


def _fleet_pool_lines(allocation):
    """Show the shared funding line beside each physical account's room."""
    fleet = allocation.get("chatgpt_fleet")
    if not fleet:
        return []
    components = fleet.get("components", [])
    units = sorted({c["unit"] for c in components})
    lines = ["ChatGPT fleet · one paced pool · room on its combined line to " +
             _when(fleet.get("period_end")) + ": " + _number(fleet.get("paced_room")) +
             " " + (units[0] if len(units) == 1 else "native units kept separately") +
             " · every funding component expires at its own reset"]
    for account, reading in sorted(fleet.get("readings", {}).items()):
        for window in reading.get("readings", []):
            lines.append(f"  {account} · {_number(window['room_to_aim'])} {window['unit']} "
                         f"to its 95% line after p90 standing, in-flight and coming-period work"
                         f" · resets {_when(reading.get('reset'))}")
    return lines


# @beacon[
#   id=oc-allocator-cockpit@project_attention,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Splits one look's typed attention from the room that would help: cockpit_attention notices supply attention in their own words, never a regex over prose, and unused room continues to come from the existing pool projection.,
# ]
def _project_attention(allocation, pools=None):
    """Attention from the look's own record or its typed notices; room help from the shared projection."""
    view = dict(allocation or {})
    typed = [notice for notice in view.get("notices") or () if isinstance(notice, dict)]
    room, seen = [], set()
    for notice in typed:
        if notice.get("state") not in (None, "active", "pending"):
            continue
        if notice.get("scope") != "room_help":
            continue
        line = notice.get("headline") or notice.get("code") or ""
        if line and line not in seen:
            seen.add(line)
            room.append(line)
    if isinstance(view.get("needs_you"), list):
        return view, room
    needs = [notice.get("headline") or notice.get("code") or "" for notice in typed
             if notice.get("state") in (None, "active", "pending")
             and notice.get("scope") == "cockpit_attention"]
    if typed:
        view["needs_you"] = needs
        view["headline"] = f"{len(needs)} needs you" if needs else "nothing needs you"
    if pools is not None:
        # Reuse the existing pool-render seam, forecast and one-day selection.
        for line in _pool_lines(pools):
            if line.endswith(": at current burn; permissions not read") and line.split(" · ", 1)[0] not in seen:
                seen.add(line.split(" · ", 1)[0])
                room.append(line)
    return view, room


def _text(item):
    if isinstance(item, str):
        return item
    return item.get("text") or item.get("what") or item.get("detail") or json.dumps(item, ensure_ascii=False)


# @beacon[
#   id=oc-allocator-cockpit@project_notes,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Projects typed notices and one look's own notes for display: typed notices supply scope, severity and headline directly, pricing provenance is grouped once, a single in-flight fleet note loses its storage program prefix, unpriced selected seats are counted once across the fleet and nothing here gates a decision.,
# ]
def _project_notes(notices, allocation=None, programs=None):
    """Typed notices first, then the look's own notes with one actual selected-seat price gap."""
    groups, order, seen = {}, [], set()
    unpriced = set()
    for notice in notices or ():
        if isinstance(notice, dict):
            if notice.get("state") not in (None, "active", "pending"):
                continue
            text = _text(notice.get("headline") or notice.get("code") or "")
            detail = notice.get("detail") or notice.get("detail_json") or {}
            if isinstance(detail, dict) and detail.get("note"):
                text = _text(detail["note"])
            if not text or text in seen:
                continue
            seen.add(text)
            order.append(text)
            continue
        text = _text(notice)
        gap = re.search(r"Unpriced seat: (\S+) \| (.+) \| (\S+)$", text)
        if gap:
            unpriced.add(gap.groups())
            continue
        if ": Fleet: " in text:
            text = "Fleet: " + text.split(": Fleet: ", 1)[1]
        if text in seen:
            continue
        seen.add(text)
        pricing = re.fullmatch(
            r"(\S+@\S+) in (.+): "
            r"(priced from the same model in another role|list price times block tokens per hour; unmeasured(?:; .+)?)",
            text)
        unmapped = re.fullmatch(r"(.+): Unmapped role (.+): keeps its cast as written \(strict\)\.", text)
        if pricing:
            seat, role, kind = pricing.groups()
            key = ("pricing", kind, seat)
        elif unmapped:
            program, role = unmapped.groups()
            key = ("unmapped", program)
        else:
            order.append(text)
            continue
        if key not in groups:
            groups[key] = []
            order.append(key)
        if role not in groups[key]:
            groups[key].append(role)
    result = []
    for item in order:
        if isinstance(item, str):
            result.append(item)
        elif item[0] == "pricing":
            _, kind, seat = item
            result.append(f"{kind[0].upper() + kind[1:]}: {seat} ({', '.join(groups[item])})")
        else:
            roles = groups[item]
            result.append(f"{item[1]}: Unmapped {'role' if len(roles) == 1 else 'roles'} "
                          f"{', '.join(roles)}: keeps its cast as written (strict).")
    count = 0
    for row in (allocation or {}).get("programs", []):
        if row.get("state") not in {"running", "starting"} or not row.get("lines"):
            continue
        key = _key(row)
        compiled = (programs or {}).get(key, {})
        overrides = compiled.get("role_overrides", {})
        for kind in ("seats", "role_seats"):
            for block, choices in (row.get(kind) or {}).items():
                ladder = (overrides.get(block, {}).get("ladder", block) if kind == "role_seats" else block)
                choices = choices if isinstance(choices, list) else [choices]
                for choice in choices:
                    if (key, ladder, choice.get("seat")) in unpriced:
                        count += choice.get("lines", 1) if ladder == "implementers" else 1
    if count:
        result.append(f"{count} selected seats have no price at all and are charged nothing")
    return result


# @beacon[
#   id=oc-allocator-cockpit@dry_paragraph,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Compares proposals with the shared observed-line projection rather than a saved serving cap; keeps short sentences and all legacy facts with local timestamps.,
# ]
def _dry_paragraph(allocation, compiled_index=None):
    """Compare with observed lines on every call path; full reasons remain above."""
    proposals = []
    observed_any = False
    for row in allocation.get("programs") or []:
        observed = _observation(row, (compiled_index or {}).get(_key(row), {}))
        if not observed.get("state") and observed.get("lines") is None:
            continue
        observed_any = True
        name = row.get("words") or _key(row)
        if _would(row, observed):
            if row.get("state") == "running":
                proposals.append(f"I would run {name} at {_lines(row.get('lines', '?'))}" +
                                 (f" instead of {_lines(observed['lines'])}." if observed.get("lines") is not None else "."))
            elif row.get("state") == "waiting":
                wait = row.get("wait") or {}
                proposals.append(f"I would wait to resume {name}" +
                                 (f" until {_when(wait['until'])}." if wait.get("until") else "."))
            else:
                proposals.append(f"I {_would(row, observed)} {name}.")
        elif (row.get("changes") or
              any(k in observed and row.get(k) is not None and row.get(k) != observed[k]
                  for k in ("seats", "role_seats", "audit_level", "final_audit"))):
            proposals.append(f"I would change {name}'s seats or audit settings; the details are above.")
    if observed_any and allocation.get("mode", "dry_run") in ("dry_run", "frozen"):
        return "This is a dry run: nothing was sent or launched. " + (
            " ".join(proposals) if proposals else "The recorded allocation would stay as it is.")
    paragraph = allocation.get("dry_run_paragraph") or allocation.get("dry_run")
    if isinstance(paragraph, str):
        return _local_times(" ".join(paragraph.split()))
    for note in allocation.get("notes") or []:
        if isinstance(note, str) and note.lower().startswith("dry run"):
            return _local_times(" ".join(note.split()))
    changes = []
    for row in allocation.get("programs") or []:
        for change in row.get("changes") or []:
            changes.append(f"{row.get('words') or _key(row)}: {_text(change)}")
    return ("In this dry run, nothing was sent. It would change " + "; ".join(changes) + "."
            if changes else "In this dry run, nothing was sent. The look records no changes to send.")


def _observation(row, compiled):
    """Keep captured worker counts distinct from an unobserved legacy line cap."""
    if row.get("observed") is not None:
        observed = dict(row["observed"])
    elif row.get("state") == "not_on_queue":
        return {"state": "not_on_queue", "lines": row.get("lines")}
    else:
        current = compiled.get("current") or {}
        observed = {**current, "state": current.get("state", compiled.get("state"))}
    if observed.get("observed_lines") is not None:
        observed["lines"] = observed["observed_lines"]
    elif row.get("observed") is None and observed.get("lines") is not None:
        observed["line_cap"] = observed.pop("lines")
    return observed


def _would(row, observed):
    """Suppress a no-op against a captured count or a labelled legacy cap."""
    state, lines = row.get("state"), row.get("lines")
    if state == observed.get("state") and (
            lines == observed.get("lines") or
            observed.get("lines") is None and lines == observed.get("line_cap")):
        return ""
    if state == "running":
        return f"would run {_lines(lines)}"
    return {"paused": "would pause", "waiting": "would wait", "held": "would hold",
            "queued": "would queue", "halted": "would halt"}.get(state, f"would be {_words(state)}")


def _dry_headline(allocation, compiled_index):
    rows = allocation.get("programs") or []
    observed = [_observation(row, compiled_index.get(_key(row), {})) for row in rows]
    known = [o for o in observed if o.get("state")]
    running = sum(o["state"] == "running" for o in known)
    outside = sum(o["state"] == "not_on_queue" for o in known)
    facts = f"{running} running, {len(known) - running - outside} waiting"
    if outside:
        facts += f", {outside} not on the queue"
    if len(known) != len(rows):
        facts += f", {len(rows) - len(known)} observed states not recorded"
    proposal = allocation.get("headline") or "the look did not record a headline"
    return facts + " · dry run would leave " + proposal


def _wait_text(wait):
    """A saved wait is a sentence, not a clause pasted after an extra 'for'."""
    target = wait.get("for") or _words(wait.get("reason", "reason not recorded"))
    target = re.sub(r"(\S+)/(\w+) has room",
                    lambda m: f"{m[1]}'s {_words(m[2])} room", target)
    target = re.sub(r"(\S+)/(\w+)", lambda m: f"{m[1]}'s {_words(m[2])} window", target)
    join = "because" if re.search(r"\bran\b|\bis lowest\b", target) else "for"
    return (f"waits until {_when(wait.get('until'))} {join} {target.rstrip('.')}"
            f" ({_words(wait.get('reason', 'reason not recorded'))}).")


def _audit_comparison(program="PROGRAM"):
    target = json.dumps(program) if program != "PROGRAM" else program
    return f"Compare audits: oc.sh allocator price --program {target} --vary audit_level=light,standard,thorough"


def _demand_value(value):
    """Display recorded demand values without deriving, clamping or feeding them."""
    if value is None:
        return "not recorded"
    return f"{value:.4g}" if type(value) in (int, float) else str(value)


# @beacon[
#   id=oc-allocator-cockpit@demand_line,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Shows one recorded demand line including evidence work left not fed and the guard comparison; missing figures remain visible without a second adapter.,
# ]
def _demand_line(block):
    """Explain the recorded figures, including compiled-only and incomplete blocks."""
    block = block if isinstance(block, dict) else {}
    evidence = block.get("evidence")
    evidence = evidence if isinstance(evidence, dict) else {}
    guard = block.get("guard")
    guard = guard if isinstance(guard, dict) else {}
    work = block.get("work_left")
    work_text = (f"{_demand_value(work.get('pieces'))} pieces" if isinstance(work, dict)
                 else _demand_value(work))
    text = (f"  demand: {_demand_value(block.get('shape'))} · {_demand_value(block.get('cadence'))}"
            f" · duty {_demand_value(block.get('duty'))}"
            f" ({_demand_value(block.get('duty_label'))};"
            f" evidence {_demand_value(evidence.get('evidence_days'))} days)"
            f" · burst {_demand_value(block.get('burst'))}"
            f" · effective burst {_demand_value(block.get('effective_burst'))}"
            f" · the Conductor figure {_demand_value(block.get('conductor'))}"
            f" · lines possible {_demand_value(block.get('lines_possible'))}"
            f" · work left {work_text} (not fed)")
    if guard.get("tripped"):
        text += (f" · The guard tripped: {_demand_value(guard.get('last_6h_line_hours'))}"
                 f" primary line-hours in 6 h exceeded {_demand_value(guard.get('threshold_line_hours'))};"
                 " this look plans it flat out.")
    return text


# @beacon[
#   id=oc-allocator-cockpit@render,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Separates captured facts from proposals with full why lines recorded demand figures and ChatGPT combined funding beside physical account room; unused room stays outside attention.,
# ]
def render(allocation: dict, state: dict, programs: dict, *, pools=None) -> str:
    """Render captured facts, recorded demand and full reasons without changing choices."""
    allocation, room_help = _project_attention(allocation, pools)
    index = _program_index(programs)
    index.update({_key(r): {**index.get(_key(r), {}), **r} for r in allocation.get("programs") or []})
    look = allocation.get("look")
    age = max(0, pools["as_of"] - look) if pools and look is not None else 0
    compiled_index = {}
    for key, compiled in _program_index(programs).items():
        saved = state.get("programs", {}).get(key, {})
        observed = compiled.get("current") or saved
        if observed.get("observed_lines") is not None:
            observed = {**observed, "lines": observed["observed_lines"]}
        compiled_index[key] = {**compiled, "current": observed,
                               "state": compiled.get("state") or saved.get("state")}
    dry = _mode(allocation, state, index) in ("dry run", "frozen")
    headline = (_dry_headline(allocation, compiled_index) if dry else
                allocation.get("headline") or "the look did not record a headline")
    if not dry and (outside := sum(r.get("state") == "not_on_queue" for r in allocation.get("programs") or [])):
        headline += f" · {outside} not on the queue"
    lines = [f"ALLOCATOR · {_when(look)} · {headline}" +
             (f" · last look {_number(age / 60)} min ago" if age > 1800 else "")]
    change = allocation.get("next_change") or {}
    lines.append(f"Next change expected: {_when(change.get('at'))}, {change.get('what', 'not recorded')}"
                 f" · why: {change.get('why', 'not recorded')}")
    pool_lines = _pool_lines(pools) if pools is not None else _recorded_pools(allocation)
    lines.extend(line for line in pool_lines if not line.endswith(": at current burn; permissions not read"))
    lines.extend(_fleet_pool_lines(allocation))
    if room_help:
        lines.append("Would help: " + "; ".join(room_help))
    lines.append("PROGRAMS · class · care · lines · seats different from cast · pace · finishes")
    for row in allocation.get("programs") or []:
        key = _key(row)
        compiled = compiled_index.get(key, {})
        pace = None if row.get("state") == "not_on_queue" else row.get("pace_hours")
        pace_text = ("pace not recorded" if pace is None else "on pace" if pace == 0 else
                     f"{_number(abs(pace))} h {'in hand' if pace > 0 else 'over its share'}")
        if pace is not None and row.get("pace_window"):
            account, _, window = row["pace_window"].partition("/")
            pace_text += f" on {account}" + (f" ({_words(window)})" if window else "")
        audits = row.get("audit_level")
        audit_text = f" · audit {audits}" if audits else ""
        if row.get("final_audit"):
            audit_text += " and final"
        state_text = _words(row.get("state", "state not recorded"))
        line_text = _lines(row.get("lines", "?"))
        if dry:
            observed = _observation(row, compiled)
            state_text = _words(observed.get("state") or "observed state not recorded")
            line_text = _lines(observed.get("lines", "?"))
            if observed.get("lines") is None and observed.get("line_cap") is not None:
                line_text = f"cap {_lines(observed['line_cap'])}; observed count not recorded"
            if would := _would(row, observed):
                line_text += f" · {would}"
        if row.get("preview_only") and row.get("preview_decider") == "greedy":
            state_text += " · preview (rule fill)"
        lines.append(f"{_name(key, index)} · {row.get('class', compiled.get('class', 'class not recorded'))}"
                     f" · {row.get('care', compiled.get('care', 'care not recorded'))}"
                     f" · {line_text} · {_seats(row, compiled)}{audit_text}"
                     f" · {pace_text} · finishes {_finish(row)} · {state_text}")
        choices = row.get("to_change_it") or []
        consequence = "; ".join(_text(c) for c in choices) or "options not recorded"
        if row.get("options_at") is not None and row["options_at"] != look:
            consequence += f" (options from {_when(row['options_at'])})"
        reason = row.get("why") or "reason not recorded"
        if row.get("break_even"):
            reason += f"; {row['break_even']}"
        lines.append(f"  why: {reason} · to change it: {consequence}")
        if "demand" in compiled:
            lines.append(_demand_line(compiled["demand"]))
    if not allocation.get("programs"):
        lines.append("Program choices not recorded in this look.")
    if not any("oc.sh allocator price" in _text(note) and "--vary audit_level=" in _text(note)
               for note in allocation.get("notes") or []):
        lines.append(_audit_comparison())
    lines.append("WAITING" + ("" if allocation.get("waiting") else " · none"))
    for wait in allocation.get("waiting") or []:
        lines.append(f"{_name(_key(wait), index)} {_wait_text(wait)}")
    lines.append("DUE NEXT" + ("" if allocation.get("due_next") else " · none"))
    for due in allocation.get("due_next") or []:
        delivery = due.get("delivery_state") or (due.get("receipt") or {}).get("delivery_state")
        pending = ("sent, not yet confirmed" if delivery not in ("delivered", "acknowledged") else
                   "sent; boundary not yet applied")
        if not due.get("sent"):
            pending = "not sent"
        lines.append(f"{_name(_key(due), index)} · {due.get('change', 'change not recorded')}"
                     f" · {_when(due.get('at', 'boundary not recorded'))} · {pending}"
                     + (f" at {_when(due['sent'])}" if due.get("sent") else ""))
    lines.append("NEEDS YOU" + ("" if allocation.get("needs_you") else " · nothing"))
    lines.extend(_text(item) for item in allocation.get("needs_you") or [])
    changes = allocation.get("last_changes") or state.get("last_changes") or []
    lines.append("LAST CHANGES" + ("" if changes else " · none recorded"))
    for item in changes:
        if isinstance(item, str):
            lines.append(item)
        else:
            lines.append(f"{_when(item.get('at') or item.get('time'))} · {_name(_key(item), index)}"
                         f" · {_text(item)} · undo: oc.sh allocator undo {_key(item)}")
    notes = [*(allocation.get("notes") or []), *((pools or {}).get("notes") or []),
             *(programs.get("unresolved", []) if isinstance(programs, dict) else [])]
    for note in _project_notes(notes, allocation, _program_index(programs)):
        if note.lower().startswith("dry run"):
            continue
        lines.append(f"Note: {_local_times(note)}")
    mode = _mode(allocation, state, index)
    lines.append(f"MODE · {mode}")
    if mode in ("dry run", "frozen"):
        lines.append(_dry_paragraph(allocation, compiled_index))
    return "\n".join(lines) + "\n"


def _read_json(path, notes):
    """Read the saved value through the shared codec, restoring typed tuple keys."""
    from allocator_stability.frozen import load
    try:
        return load(path)
    except (OSError, ValueError) as error:
        notes.append(f"{Path(path).name} unavailable: {error}")
        return {}


# @beacon[
#   id=oc-allocator-cockpit@latest,
#   slice_labels=opc-allocator,opc-engine,
#   kind=ast,
#   comment=Reads the newest committed look through Room alone: one allocator_report/1 envelope for the loop state and typed notices, then the look_snapshot artifact its generation names, opened and verified by Room.allocator_artifacts; a missing store or artifact is said, never filled from a sidecar; a tampered or deleted registered artifact raises CoverageError (exit 5).,
# ]
def _latest(directory):
    """The newest committed look from engine.sqlite3 and its registered artifact; no legacy file is read."""
    notes = []
    report, look = {}, {}
    rows = []
    from engine.alloc import CoverageError
    from engine.room import Room
    room = None
    try:
        room = Room.open()
    except Exception as error:  # no store, no schema: the same honest answer the sidecar used to give
        notes.append(f"engine.sqlite3 unavailable: {error}")
    if room is not None:
        rows = []
        try:
            report = room.allocator_report().get("data") or {}
            rows = ((room.allocator_artifacts(look_id=report.get("look_id"), artifact_kind="look_snapshot",
                                             limit=1).get("data") or {}).get("items") or [])
            if not rows:
                rows = ((room.allocator_artifacts(artifact_kind="look_snapshot", limit=1).get("data") or {})
                        .get("items") or [])
        except CoverageError:  # a tampered or deleted registered artifact fails closed, never a sidecar
            raise
        except Exception as error:  # noqa: BLE001 — an unreadable report is reported, never guessed at
            notes.append(f"the allocator report is unreadable: {error}")
            rows = []
        finally:
            room.store.close()
        if rows:
            path = Path(rows[0]["path"])
            look = _read_json(path, notes)
        elif not report:
            notes.append("no look is registered in engine.sqlite3")
    path = Path(rows[0]["path"]) if rows else None
    allocation = dict(look.get("allocation") or look or {})
    if isinstance(report.get("notices"), list):
        allocation["notices"] = list(report["notices"])
    try:
        from oc_allocator_loop import _load_loop_state
        state = _load_loop_state()
    except CoverageError:  # an unimported or corrupt store stays a typed failure in the cockpit
        raise
    except Exception as error:  # noqa: BLE001 — the cockpit still renders the recorded look
        notes.append(f"the loop state is unreadable: {error}")
        state = {}
    return state, look, allocation, path, notes


def _compiled(record, directory, notes):
    compiled = record.get("compiled_programs") or record.get("programs")
    if isinstance(compiled, dict) and compiled.get("schema") == "allocator-programs/1":
        return compiled
    if record.get("problem", {}).get("programs"):
        # Older G1 records already keep the compiled fields inside their problem.
        return {"schema": "allocator-programs/1", "programs": record["problem"]["programs"]}
    try:
        from oc_allocator_compile import compile_from_room
    except ImportError:
        notes.append("Program cast and ladder markings not built yet (G2).")
        return {}
    try:
        return compile_from_room()
    except Exception as error:  # noqa: BLE001 — the recorded choices still render without the cast
        notes.append(f"Program cast and ladder markings unavailable: {error}; the recorded choices still render.")
        return {}


def _atomic_text(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(text)
        temporary.replace(path)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


def _invoke(arguments):
    from allocator_actuation import _invoke as invoke
    return invoke(arguments)


def _print_receipt(result):
    text = result.get("stdout", "").strip() or result.get("stderr", "").strip() or result.get("error")
    if text:
        print(text)
    return result.get("exit_code") if result.get("exit_code") is not None else 2


def _statements_missing(receipt, verb):
    diagnostic = receipt.get("stderr", "") + receipt.get("stdout", "")
    return (f"invalid choice: '{verb}'" in diagnostic or
            ("allocator_statements" in diagnostic and any(
                word in diagnostic.lower() for word in ("not found", "no such", "no script", "unknown script"))))


def _record_view(record, allocation):
    """Project observations and both recent-burn and since-reset pace without record writes."""
    view = copy.deepcopy(allocation)
    problem_index = _program_index(record.get("problem") or {})
    windows = {w["id"]: w for w in record.get("problem", {}).get("windows") or []}
    for pool in view.get("pools") or []:
        if window := windows.get(pool.get("binding")):
            pool["since_reset_pace"] = _since_reset_pace(window, view.get("look"))
    for row in view.get("programs") or []:
        program = problem_index.get(_key(row), {})
        if program.get("current") is not None:
            row["observed"] = _observation({}, program)
        credits = program.get("credit_hours") or {}
        if row.get("pace_window") is None and credits:
            source = min(credits, key=lambda wid: (credits[wid], wid))
            if credits[source] == row.get("pace_hours"):
                row["pace_window"] = source
    if record.get("paragraph"):
        view.setdefault("dry_run_paragraph", record["paragraph"])
    if not view.get("last_changes"):
        view["last_changes"] = [
            {"key": a["key"], "at": a.get("at"), "what": a.get("summary") or
             f"{a.get('kind', 'change')} · {a.get('why', 'reason not recorded')}"}
            for a in record.get("actions") or [] if a.get("attempted") and not a.get("dry_run")]
    return view


# @beacon[
#   id=oc-allocator-cockpit@status,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Reads fresh pools and overlays resolved demand from the recorded problem on a copied compiled envelope; renders without record writes and delegates explicit publication to the statements launcher.,
# ]
def status(args):
    """Show the latest decision and its resolved demand, writing only the local cockpit."""
    from engine.alloc import CoverageError
    from allocator_status import _read_status_inputs, build_status
    from oc_allocator import _ledger_settings
    inputs, notes = _read_status_inputs(args)
    pools = build_status(inputs["usage"], inputs["running"], now=args.now,
                         ledger_settings=_ledger_settings(), agents_dir=args.agents_dir, notes=notes)
    directory = _directory()
    state, record, allocation, path, gaps = _latest(directory)
    if allocation:
        programs = _compiled(record, directory, gaps)
        if any("demand" in p for p in _program_index(programs).values()):
            programs = copy.deepcopy(programs)
            try:
                problem = _problem(record, path)
            except CoverageError:
                raise
            except (OSError, ValueError):
                # An unavailable sidecar must not hide the saved compiled block.
                problem = record.get("problem") or {}
            resolved = _program_index(problem)
            for key, program in _program_index(programs).items():
                if "demand" in program and "demand" in resolved.get(key, {}):
                    program["demand"] = copy.deepcopy(resolved[key]["demand"])
        view = _record_view(record, allocation)
        view["notes"] = list(view.get("notes") or []) + gaps
        text = render(view, state, programs, pools=pools)
    else:
        _, room_help = _project_attention({}, pools)
        text = (f"ALLOCATOR · {_when(pools['as_of'])} · no recorded look\n" +
                "\n".join(line for line in _pool_lines(pools)
                          if not line.endswith(": at current burn; permissions not read")) + "\n" +
                ("Would help: " + "; ".join(room_help) + "\n" if room_help else "") +
                 "\n".join(f"Note: {note}" for note in _project_notes([*pools.get("notes", []), *gaps])) +
                "\nno look has run yet: oc.sh allocator run\n")
    output = Path(args.out).expanduser() if args.out else directory
    _atomic_text(output / "cockpit.txt", text)
    if args.json:
        print(json.dumps({"pools": pools, "allocation": allocation or None, "state": state or None},
                         ensure_ascii=False, indent=2, sort_keys=True))
    else:
        sys.stdout.write(text)
    if args.publish:
        receipt = _invoke(["allocator_statements", "publish", "--file",
                           str((output / "cockpit.txt").resolve())])
        if _statements_missing(receipt, "publish"):
            print("publish: not built yet (G2)", file=sys.stderr)
            return 2
        if args.json:
            message = receipt.get("stdout", "").strip() or receipt.get("stderr", "").strip() or receipt.get("error")
            if message:
                print(message, file=sys.stderr)
            return receipt.get("exit_code") if receipt.get("exit_code") is not None else 2
        return _print_receipt(receipt)
    return 0


def _find_program(program, allocation):
    return next((row for row in allocation.get("programs") or []
                 if program in (_key(row), row.get("words"))), None)


# @beacon[
#   id=oc-allocator-cockpit@why,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Explains proven seat changes and causal readings with the actual decider; --all exposes every selected seat and saved reading without commands or writes.,
# ]
def why(args):
    """Name the row's actual decider and causal readings; --all reaches every reading."""
    state, record, allocation, _, gaps = _latest(_directory())
    row = _find_program(args.program, allocation)
    if not row:
        print("why: no recorded choice for " + args.program +
              ("; no look has run yet" if not allocation else " in the latest look"))
        return 2
    decider = ("preview (rule fill)" if row.get("preview_only") and row.get("preview_decider") == "greedy" else
               allocation.get("decider", "not recorded"))
    print(f"{row.get('words') or _key(row)} · look {_when(allocation.get('look'))}"
          f" · decided by {decider}")
    print(f"Your setting: class {row.get('class', 'not recorded')}"
          f" · care {row.get('care', 'not recorded')} · {_lines(row.get('lines', '?'))}")
    print(f"Why: {row.get('why') or 'reason not recorded'}")
    wait = row.get("wait") or next((w for w in allocation.get("waiting") or [] if _key(w) == _key(row)), {})
    if wait:
        print(f"Rule: {_words(wait.get('reason', 'not recorded'))}"
              f" · {_wait_text(wait)}")
    print(f"Break-even: {row.get('break_even') or 'not recorded in this look'}")
    compiled = _program_index(record.get("compiled_programs") or record.get("problem") or {}).get(_key(row), {})
    show_all = getattr(args, "all", False)
    print(("Selected seats: " if show_all else "Seats different from cast: ") +
          _seats(row, compiled, all_seats=show_all))
    for name, block in (compiled.get("ladders") or {}).items():
        if block.get("strict"):
            print(f"Permitted {_words(name)}: strict keeps its cast as written")
        else:
            choices = " or ".join(
                f"{s.get('agent') or s.get('seat')} ({_words(s.get('tier', 'tier not recorded'))})"
                for s in block.get("seats") or [])
            print(f"Permitted {_words(name)}: {choices or 'no seats recorded'}")
    windows = (record.get("context") or record.get("evaluator_context") or {}).get("windows", [])
    if not windows:
        windows = record.get("problem", {}).get("windows", [])
    binding = set(row.get("binding_windows") or [])
    legacy = row.get("binding")
    binding.update(legacy if isinstance(legacy, list) else [legacy] if legacy else [])
    if wait.get("window"):
        binding.add(wait["window"])
    show_all = getattr(args, "all", False)
    shown = 0
    for window in windows:
        if not show_all and window.get("id") not in binding:
            continue
        shown += 1
        print(f"Reading at {_when(window.get('observed_at', allocation.get('look')))}: {window['id']}"
              f" · {_number(window.get('used'))}/{_number(window.get('limit', window.get('size')))}"
              f" {window.get('unit', 'unit not recorded')} · {window.get('basis', 'basis not recorded')}"
              f" · resets {_when(window.get('resets_at', window.get('reset')))}")
    if not windows:
        print("Reading: the look did not retain its meter readings; no observation is inferred.")
    elif not show_all:
        if not shown:
            print("Reading: the binding reading was not recorded; no observation is inferred.")
        omitted = len(windows) - shown
        if omitted:
            print(f"{omitted} other {'reading is' if omitted == 1 else 'readings are'} saved; "
                  f"use why {args.program} --all to see every reading.")
    saved = state.get("programs", {}).get(_key(row), {})
    if saved.get("pinned_until"):
        print(f"Undo holds its previous allocation until {_when(saved['pinned_until'])}")
    print("To change it: " + ("; ".join(_text(v) for v in row.get("to_change_it") or []) or
                              "options not recorded"))
    if not any("oc.sh allocator price" in _text(note) and "--vary audit_level=" in _text(note)
               for note in allocation.get("notes") or []):
        print(_audit_comparison(_key(row)))
    for note in _project_notes([*(allocation.get("notes") or []), *gaps]):
        print("Note: " + _local_times(note))
    return 0


def _gate(module, verb, gate):
    try:
        return importlib.import_module(module)
    except ModuleNotFoundError as error:
        if error.name != module:
            raise
        print(f"{verb}: not built yet ({gate})")
        return None


def _problem(record, path):
    """The look's own problem input, restoring typed keys through the shared codec at the artifact boundary."""
    from allocator_stability.frozen import load
    from engine.alloc import CoverageError
    look_id = record.get("look_id") or (record.get("allocation") or {}).get("look_id")
    if look_id:
        try:
            from engine.room import Room
            room = Room.open()
        except Exception:  # noqa: BLE001 — the recorded copy below is the answer
            room = None
        if room is not None:
            try:
                rows = ((room.allocator_artifacts(look_id=look_id, artifact_kind="problem_input",
                                                 limit=1).get("data") or {}).get("items") or [])
            except CoverageError:  # a tampered or deleted registered artifact fails closed, never the copy
                raise
            except Exception:  # noqa: BLE001 — an unverified artifact is not used
                rows = []
            finally:
                room.store.close()
            if rows:
                try:
                    return load(rows[0]["path"])
                except (OSError, ValueError):
                    pass
    return copy.deepcopy(record.get("problem") or {})


# @beacon[
#   id=oc-allocator-cockpit@plan,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Completes saved plans from cast and selected seats and carries the row's native Extras grant; null audits use the compiled level or standard without choosing alternatives.,
# ]
def _plan(row, program=None):
    """Complete saved seats and their Extras grant, never choose preferred alternatives."""
    program = program or {}
    plan = {k: copy.deepcopy(row[k]) for k in (
        "lines", "audit_level", "final_audit", "seats", "role_seats", "wait_until", "logins", "accounts", "extras")
            if k in row} | {"program": _key(row),
                            "wait_until": (row.get("wait") or {}).get("until")}
    if not plan.get("audit_level"):
        plan["audit_level"] = program.get("audit_level_fixed") or program.get("audit_level") or "standard"
    norm = lambda role: " ".join(str(role).replace("_", " ").replace("-", " ").casefold().split())
    seats, role_seats = {}, {}
    current = program.get("current") or {}
    for name, block in (program.get("ladders") or {}).items():
        cast = [copy.deepcopy(s) for s in program.get("cast") or []
                if norm(s.get("role") or s.get("seat_role")) in {norm(r) for r in block.get("roles", [])}]
        if cast:
            seats[name] = cast if name == "implementers" else cast[0]
            # A shared ladder can have different cast seats for its individual roles.
            if name != "implementers" and name not in (current.get("seats") or {}) and name not in (row.get("seats") or {}):
                for seat in cast[1:]:
                    role_seats[seat.get("role") or seat["seat_role"]] = seat
    seats.update(copy.deepcopy(current.get("seats") or {}))
    seats.update(plan.get("seats") or {})
    role_seats.update(copy.deepcopy(current.get("role_seats") or {}))
    role_seats.update(plan.get("role_seats") or {})
    plan.update(seats=seats, role_seats=role_seats)
    return plan


def _price_text(tag):
    """Render the tag's figures and its own demand label without recomputing either."""
    figures = tag.get("figures") or {}
    finish = figures.get("finish") or {}
    label = finish.get("label", "unmeasured")
    parts = ["finishes " + " – ".join(_figure({"value": finish.get(k), "label": label}, date=True)
                                     for k in ("median", "p90"))]
    for name, unit in (("accepted_line_hours_per_day", "accepted line-hours a day"),
                       ("repair_rounds", "repair rounds"), ("defects_left", "defects left (estimate)")):
        parts.append(f"{_figure(figures.get(name))} {unit}")
    work = figures.get("work") or {}
    for name, word in (("done_line_hours", "done"), ("deferred_line_hours", "deferred"),
                       ("lost_line_hours", "lost")):
        parts.append(f"{_figure(work.get(name))} line-hours {word}")
    for window in tag.get("windows") or []:
        spend = window.get("spend") or {}
        share = window.get("share_of_room")
        parts.append(f"{window['window']}: {_figure({'value': spend.get('mean'), 'label': spend.get('label')})}"
                     f" {window.get('unit', 'unit not recorded')}"
                     f" · {_number(share * 100 if share is not None else None)}% of room")
    fits = tag.get("fits_now") or {}
    parts.append("fits now" if fits.get("fits") else
                 f"waits for {fits.get('refused_by', 'limit not recorded')}"
                 f" until {_when(fits.get('until'))} · {_words(fits.get('rule', 'rule not recorded'))}")
    if tag.get("demand_label") is not None:
        parts.append(tag["demand_label"])
    return " · ".join(parts)


# @beacon[
#   id=oc-allocator-cockpit@compiled_variant,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Recompiles one saved class or care variant through G2 joins recorded-context prices and reapplies recorded demand once through its sole adapter; what-if and efficient neighbors share this path.,
# ]
def _compiled_variant(problem, statements, program_key, field, value, compiler, evaluator, context):
    """Recompile permissions and use the sole adapter once with this look's demand."""
    if not statements:
        return None
    candidate, statements = copy.deepcopy(problem), copy.deepcopy(statements)
    changed = next(p for p in candidate["programs"] if _key(p) == program_key)
    root = changed.get("program")
    if root and root in statements.get("programs", {}):
        statements["programs"][root].setdefault("policy", {})[field] = value
    else:
        entry = next((q for q in statements.get("queue", {}).get("entries", [])
                      if q.get("words") == changed.get("words")), None)
        if entry is None:
            return None
        entry[field] = value
    from oc_allocator import AGENTS_DIR
    compiled = compiler.compile_programs(statements, {}, str(AGENTS_DIR))
    updated = next((p for p in compiled["programs"] if
                    (root and p.get("program") == root) or p.get("words") == changed.get("words")), None)
    if updated is None:
        return None
    original = copy.deepcopy(changed)
    for name, setting in updated.items():
        if name not in ("key", "program"):
            changed[name] = copy.deepcopy(setting)
    ratios = evaluator.option_ratios(changed, context)
    for name, pricing in (ratios.get("prices") or {}).items():
        changed.setdefault("prices", {}).setdefault(name, pricing)
    levels = {row["audit_level"] for row in changed.get("options", [])}
    changed.setdefault("options", []).extend(row for row in ratios.get("options", [])
                                           if row["audit_level"] not in levels)
    for seat, speed in (ratios.get("speed") or {}).items():
        changed.setdefault("speed", {}).setdefault(seat, speed)
    if "demand" in original and "demand" in changed:
        from oc_allocator_demand import reapply_recorded
        reapply_recorded(
            original, changed, now=problem["now"],
            first_period_hours=(problem["periods"][0]["end"] - problem["now"]) / 3600,
            windows=problem["windows"])
    return candidate


def _word_variants(problem, record, program_key, compiler, evaluator, context):
    if not record.get("statements") or compiler is None:
        return {}
    original = next(p for p in problem["programs"] if _key(p) == program_key)
    language = problem["language"]
    variants = {}
    for field, order in (
            ("class", sorted(language["classes"], key=lambda name: language["classes"][name]["patience_hours"])),
            ("care", sorted(language["care"], key=lambda name: -language["care"][name]["importance"]))):
        index = order.index(original[field])
        for adjacent in (index - 1, index + 1):
            if 0 <= adjacent < len(order):
                value = order[adjacent]
                variant = _compiled_variant(problem, record["statements"], program_key, field, value,
                                            compiler, evaluator, context)
                if variant is not None:
                    variants[f"{field}={value}"] = variant
    return variants


# @beacon[
#   id=oc-allocator-cockpit@what_if,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Re-solves and prices saved choices then calls the solver efficient set with G2-recompiled neighbors; every selected seat and unavailable alternative stays visible without writes or commands.,
# ]
def what_if(args):
    """Price one saved counterfactual and its authoritative one-word neighbors."""
    _, record, allocation, path, _ = _latest(_directory())
    before = _find_program(args.program, allocation)
    if not before:
        print(f"what-if: no recorded choice for {args.program}")
        return 2
    field, separator, value = args.change.partition("=")
    if not separator or field not in ("class", "care", "lines"):
        print("what-if: use class=, care= or lines= with one value")
        return 2
    problem = _problem(record, path)
    baseline_problem = copy.deepcopy(problem)
    context = copy.deepcopy(record.get("context") or record.get("evaluator_context") or {})
    if not problem or not context:
        print("what-if: the last look did not keep its problem and evaluator inputs; no live inputs were rebuilt")
        return 2
    changed = next((p for p in problem.get("programs") or [] if _key(p) == _key(before)), None)
    if changed is None:
        print("what-if: this program was observed but was not part of the recorded problem")
        return 2
    original_program = copy.deepcopy(changed)
    evaluator = _gate("oc_allocator_price", "what-if", "G2")
    if evaluator is None:
        return 2
    if field in ("class", "care"):
        statements = copy.deepcopy(record.get("statements") or {})
        if not statements:
            print(f"what-if: the last look did not keep the statements needed for {field}; nothing changed")
            return 2
        compiler = _gate("oc_allocator_compile", "what-if", "G2")
        if compiler is None:
            return 2
        if field == "class" and value not in compiler.LANGUAGE["classes"]:
            print("what-if: class must be " + " or ".join(compiler.LANGUAGE["classes"]))
            return 2
        if field == "care":
            value = int(value) if value.isdigit() else value
            try:
                compiler.care_value(value)
            except ValueError as error:
                print(f"what-if: {error}")
                return 2
        variant = _compiled_variant(problem, statements, _key(before), field, value,
                                    compiler, evaluator, context)
        if variant is None:
            print("what-if: the recorded statements do not identify this queued program")
            return 2
        problem = variant
        changed = next(p for p in problem["programs"] if _key(p) == _key(before))
    else:
        try:
            lines = int(value)
        except ValueError:
            print("what-if: lines must be a whole number")
            return 2
        changed["hold_lines"] = lines
        changed.setdefault("rule", {})["lines"] = lines
    solver_name = "oc_allocator_plan" if allocation.get("decider") == "solver" else "oc_allocator_loop"
    solver = _gate(solver_name, "what-if", "G3" if solver_name.endswith("_plan") else "G1")
    if solver is None:
        return 2
    if allocation.get("decider") == "solver":
        from oc_allocator_compile import LANGUAGE
        result = solver.solve(problem, time_limit=LANGUAGE["defaults"]["solve_seconds"])
    else:
        result = solver.greedy_fill(problem)
    if result.get("schema") != "seat-allocation/2":
        print(f"what-if: {result.get('status', 'no allocation')} · {result.get('detail', 'reason not recorded')}")
        return 2
    after = _find_program(_key(before), result)
    if after is None:
        print("what-if: the decider did not return this program")
        return 2
    pairs = ((before, original_program), (after, changed))
    plans = [_plan(row, program) for row, program in pairs]
    tags = [evaluator.price(plan, {**context, "program": program}) if row.get("lines", 0) > 0 else None
            for plan, (row, program) in zip(plans, pairs)]
    print(f"What if {before.get('words') or args.program} had {args.change}?"
          f" · same inputs as {_when(allocation.get('look'))} · nothing changed")
    print(f"Decision: {_lines(after.get('lines', '?'))} · {_seats(after, changed, all_seats=True)}"
          f" · why: {after.get('why', 'reason not recorded')}")
    for title, tag, plan, (row, program) in zip(("As recorded", "What if"), tags, plans, pairs):
        print(f"{title}: {_price_text(tag) if tag is not None else '0 lines; no active plan to price'}")
        if tag is not None and not row.get("audit_level"):
            source = "compiled program" if program.get("audit_level_fixed") or program.get("audit_level") else "language default"
            print(f"  Audit: {plan['audit_level']} ({source}; not recorded on the choice)")
    print("~ prior; ? unmeasured. All rates, windows, multipliers and time are the recorded look's inputs.")
    efficient = getattr(solver, "efficient_set", None)
    if allocation.get("decider") == "solver" and efficient is not None:
        compiler = _gate("oc_allocator_compile", "what-if", "G2") if record.get("statements") else None
        from oc_allocator_compile import LANGUAGE
        neighbors = copy.deepcopy(baseline_problem)
        neighbors.setdefault("language", copy.deepcopy(LANGUAGE)).setdefault("defaults", {})[
            "solve_seconds"] = LANGUAGE["defaults"]["solve_seconds"]
        variants = _word_variants(neighbors, record, _key(before), compiler, evaluator, context)
        options = efficient(neighbors, _key(before), variants=variants)
        print("Other one-word choices from the recorded look:")
        for option in options:
            consequence = option.get("consequence") or (
                option.get("status", "unavailable") + ": " + option.get("reason", "not recorded"))
            print(f"  {option['setting']}: {consequence} · apply: {option['command']}")
        if not options:
            print("  No distinct one-word choices were found.")
    return 0


# @beacon[
#   id=oc-allocator-cockpit@correction,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Forwards exactly one pin never hold or set correction to allocator_statements through the one launcher runner printing its receipt and asking nothing.,
# ]
def correction(args):
    arguments = [args.verb]
    if args.verb == "pin":
        arguments += [args.program, args.ladder] + (["off"] if args.off else [])
    elif args.verb == "never":
        arguments += [args.seat, args.target]
    elif args.verb == "hold":
        arguments += [args.program, args.lines]
    else:
        arguments += [args.program, args.key, args.value]
    receipt = _invoke(["allocator_statements", *arguments])
    if _statements_missing(receipt, args.verb):
        print(f"{args.verb}: not built yet (G2)")
        return 2
    return _print_receipt(receipt)


# @beacon[
#   id=oc-allocator-cockpit@main,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Parses cockpit verbs with useful help and why --all for every saved reading and selected seat; a CoverageError from a tampered or missing registered artifact or an unimported store exits 5 with its diagnostic on stderr, and lazy gates still open no Workflowy client.,
# ]
def main(argv=None):
    """Give each cockpit verb its own help description without importing its handler's dependencies."""
    parser = argparse.ArgumentParser(prog="oc.sh allocator", description=__doc__)
    verbs = parser.add_subparsers(dest="verb", required=True)
    def command(name, description):
        return verbs.add_parser(name, help=description, description=description)
    show = command("status", "the latest decision, every pool and what changes next")
    from oc_allocator import _read_options
    _read_options(show)
    show.add_argument("--now", type=float, help="snapshot epoch time for fixtures")
    show.add_argument("--out", help="directory for the one cockpit.txt")
    show.add_argument("--json", action="store_true", help="existing pools, allocation and state schemas")
    show.add_argument("--publish", action="store_true", help="publish through allocator_statements")
    show.set_defaults(handler=status)
    explain = command("why", "the setting, rule, reading and break-even of a recorded choice")
    explain.add_argument("program")
    explain.add_argument("--all", action="store_true", help="show every saved reading and selected seat")
    explain.set_defaults(handler=why)
    counter = command("what-if", "re-solve the recorded problem; change nothing anywhere")
    counter.add_argument("program")
    counter.add_argument("change", help="class=important, care=open or lines=3")
    counter.set_defaults(handler=what_if)
    pin = command("pin", "keep one program ladder or role on its cast")
    pin.add_argument("program")
    pin.add_argument("ladder")
    pin.add_argument("off", nargs="?", choices=["off"])
    never = command("never", "remove a seat from a ladder, group or role on the ladders page")
    never.add_argument("seat")
    never.add_argument("target")
    hold = command("hold", "fix one program's lines, or lift the hold with off")
    hold.add_argument("program")
    hold.add_argument("lines")
    setting = command("set", "change just one program's class or care")
    setting.add_argument("program")
    setting.add_argument("key", choices=["class", "care"])
    setting.add_argument("value")
    for command in (pin, never, hold, setting):
        command.set_defaults(handler=correction)
    args = parser.parse_args(argv)
    from engine.alloc import CoverageError
    try:
        return args.handler(args)
    except CoverageError as error:
        print(f"oc.sh allocator {args.verb}: {error}", file=sys.stderr)
        return 5


if __name__ == "__main__":
    raise SystemExit(main())
