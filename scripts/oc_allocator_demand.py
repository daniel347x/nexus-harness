"""Demand changes the existing problem inputs, never the solver or its rules.

The compiler supplies every demand constant. Raw figures travel inside the
recorded block so a recompiled class or care variant can use the same adapter
once, including options and seats which that variant adds.
"""
from __future__ import annotations

import copy
import math

from allocator_windows import has_paced_line


def applied_duty(program):
    """Return the duty used by adapt, not the pre-guard figure shown to Dan."""
    block = program.get("demand")
    return (1 if not block or block.get("guard", {}).get("tripped")
            else block["duty"])


def _figure(value, fallback):
    """An unreadable figure uses its stated prior, without refusing the work."""
    return value if type(value) in (int, float) and math.isfinite(value) else fallback


# @beacon[
#   id=oc-allocator-demand@adapt,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Applies duty burst support floors and the Conductor figure to one per-look copy; a tripped guard keeps its display figures and a mixed ladder stays as today with one note even in a recorded variant, and the ladder is read from the typed price key without a packed split.,
# ]
def adapt(p, report, *, now, first_period_hours, windows) -> None:
    """Apply A0's rows 1 and 3–6 once; no section and row 2 stay untouched.

    Every factor is shared by all audit levels of its ladder. Unpaced parts
    retain their busy draw, null prices stay null, and Dan's hold and ceiling
    take precedence over lines possible. The raw input snapshot is recorded
    data for recompiled variants, not an additional reader or a cached report.
    Mixed ladder notes remain single facts when a recorded variant is adapted.
    """
    if "demand" not in p:
        return
    block = p["demand"]
    constants, prior = block["constants"], block["prior"]
    missing = not isinstance(report, dict) or not report
    report = report if isinstance(report, dict) else {}
    notes = copy.deepcopy(report.get("notes") or [])
    if missing:
        notes.append("No demand report is in hand; this look uses its stated word or shape prior")
    else:
        for field in ("duty", "burst", "conductor"):
            if _figure(report.get(field), None) is None:
                notes.append(f"The demand {field} figure is unreadable; this look uses its prior for that figure")
    duty = _figure(report.get("duty"), prior["d"])
    burst = _figure(report.get("burst"), prior["d90"])
    conductor = min(1, max(constants["conductor_min"],
                           _figure(report.get("conductor"), prior["conductor"])))
    block.update(
        duty=duty, duty_label=(report.get("duty_label", prior["label"])
                              if _figure(report.get("duty"), None) is not None else prior["label"]),
        burst=burst, burst_label=(report.get("burst_label", prior["label"])
                                 if _figure(report.get("burst"), None) is not None else prior["label"]),
        conductor=conductor, conductor_label=(report.get("conductor_label", prior["label"])
                                              if _figure(report.get("conductor"), None) is not None else prior["label"]),
        guard=copy.deepcopy(report.get("guard") or {
            "tripped": False, "last_6h_line_hours": None, "threshold_line_hours": None}),
        evidence=copy.deepcopy(report.get("evidence") or {
            "exposure_line_hours": 0, "evidence_days": 0, "windows": 0}),
        first_period_hours=first_period_hours)
    d = applied_duty(p)
    d90 = 1 if block["guard"].get("tripped") else burst
    b = min(1, max(d, d90, constants["burst_floor_hours"] / first_period_hours))
    raw = {name: copy.deepcopy(p.get(name, {} if name != "options" else []))
           for name in ("options", "prices", "overhead_seat_hours_per_hour")}
    block["raw_inputs"] = raw
    overhead = p.get("overhead_seat_hours_per_hour", {})
    support, always_on = {}, {}
    ladders = set(overhead) | {name for option in p.get("options", [])
                               for name in option.get("eta", {})}
    for ladder in sorted(ladders):
        etas = [option.get("eta", {}).get(ladder, 0) for option in p.get("options", [])]
        positive = [eta for eta in etas if eta > 0]
        o = overhead.get(ladder, 0)
        if positive and o > 0:
            note = f"The {ladder} ladder has both duty and overhead; its figures stay as today"
            if note not in notes:
                notes.append(note)
        elif ladder != "implementers" and positive:
            support[ladder] = min(1, max(d, constants["support_min"] / min(positive)))
        elif o > 0:
            always_on[ladder] = o
    block["ladder_duty"] = support
    block["effective_burst"] = b
    for option in p.get("options", []):
        if "accepted_per_line_hour" in option:
            option["accepted_per_line_hour"] *= d
        for ladder, factor in support.items():
            if ladder in option.get("eta", {}):
                option["eta"][ladder] *= factor
    for ladder in always_on:
        overhead[ladder] = conductor
    paced = {w["id"]: has_paced_line(w) for w in windows}
    mixed = {ladder for ladder in ladders if overhead.get(ladder, 0) > 0 and
             any(option.get("eta", {}).get(ladder, 0) > 0 for option in raw["options"])}
    for key, cells in p.get("prices", {}).items():
        # Typed ``(seat, ladder)`` joins come first; a pre-P5 compiled block may
        # still carry the old ``seat|ladder`` text, read without a packed split.
        ladder = key[1] if isinstance(key, tuple) else key.rpartition("|")[2]
        for wid, cell in cells.items():
            mean_factor = high_factor = 1
            if ladder in mixed:
                continue
            if ladder == "implementers":
                if paced.get(wid, False):
                    mean_factor, high_factor = d, b
            elif ladder in support:
                mean_factor = 1 if paced.get(wid, False) else 1 / support[ladder]
                high_factor = (b if paced.get(wid, False) else 1) / support[ladder]
            elif ladder in always_on:
                mean_factor = 1 if paced.get(wid, False) else always_on[ladder] / conductor
                high_factor = (b if paced.get(wid, False) else 1) * always_on[ladder] / conductor
            for field, factor in (("mean", mean_factor), ("p90", high_factor)):
                if cell.get(field) is not None:
                    cell[field] *= factor
    possible = block.get("lines_possible")
    if possible is not None:
        p["max_lines"] = min(p["max_lines"], max(
            possible, p.get("current", {}).get("observed_lines") or 0, p.get("hold_lines") or 0))
    block["notes"] = notes
    for note in notes:
        if note not in p.setdefault("notes", []):
            p["notes"].append(note)


# @beacon[
#   id=oc-allocator-demand@reapply_recorded,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Restores recorded raw figures beside new recompiled options and cells then calls the one adapter with the recorded demand report; the variant ceiling and its own support floors govern.,
# ]
def reapply_recorded(recorded, variant, *, now, first_period_hours, windows) -> None:
    """Make a compiled variant equal one fresh adapt with the recorded figures.

    A4 passes the recorded program before recompilation and the variant after
    its compiled fields and missing option-ratio entries have been joined.
    Existing rows use the raw figures kept in that look; new rows are already
    raw. Reapplying through adapt recomputes support duty across all levels.
    """
    if "demand" not in recorded or "demand" not in variant:
        return
    block = recorded["demand"]
    raw = block["raw_inputs"]
    options = {row["audit_level"]: row for row in raw["options"]}
    for index, row in enumerate(variant.get("options", [])):
        if row["audit_level"] in options:
            variant["options"][index] = copy.deepcopy(options[row["audit_level"]])
    for key, cells in variant.get("prices", {}).items():
        for wid in cells:
            if wid in raw["prices"].get(key, {}):
                cells[wid] = copy.deepcopy(raw["prices"][key][wid])
    variant["overhead_seat_hours_per_hour"] = copy.deepcopy(raw["overhead_seat_hours_per_hour"])
    report = {key: copy.deepcopy(block[key]) for key in (
        "duty", "duty_label", "burst", "burst_label", "conductor",
        "conductor_label", "guard", "evidence", "notes")}
    adapt(variant, report, now=now, first_period_hours=first_period_hours, windows=windows)
