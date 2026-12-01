"""A program's shape drawn (spec [ap:VXED27] §8): two pure renderers, ``svg(shape)`` for the App (one row per line,
one bar per leg, the Conductors' tenures as ticks) and ``mermaid(shape)`` for reports (a gantt: bars are legs).
Neither reads anything but the shape it is given.
"""
from __future__ import annotations

from datetime import datetime, timezone
from html import escape

COLOURS = {"done": "#2e7d32", "continues": "#1565c0", "partial": "#ef6c00", "failed": "#c62828",
           "superseded": "#757575", "running": "#6a1b9a", "dispatched": "#9e9e9e"}
ROW, LABEL, WIDTH, TOP = 18, 200, 1000, 28


def _span(shape: dict) -> tuple[float, float]:
    times = [shape.get("t0")] + [g.get("dispatched") for lane in shape.get("lanes") or [] for g in lane["legs"]]
    start = min((t for t in times if t), default=0.0)
    end = max(float(shape.get("as_of") or 0), start + 60)
    return float(start), float(end)


# @beacon[
#   id=engine-meta@svg,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=A program's shape as a hand-built SVG (spec VXED27 §8, the App's details card): a row per line with a bar per leg coloured by its status (open legs run to as_of), the Conductors' tenures as ticks along the top, a title per bar; pure over the shape.,
# ]
def svg(shape: dict) -> str:
    start, end = _span(shape)
    lanes = shape.get("lanes") or []
    height = TOP + ROW * max(1, len(lanes)) + 8
    scale = (WIDTH - LABEL - 8) / max(1.0, end - start)

    def x(t):
        return LABEL + (float(t) - start) * scale

    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {WIDTH} {height}" width="100%" '
           f'role="img" aria-label="{escape(str(shape.get("program") or ""))} as it ran">',
           f'<text x="4" y="14" font-size="12" font-weight="bold">{escape(str(shape.get("name") or shape.get("program") or ""))[:90]}</text>']
    for tenure in shape.get("tenures") or []:
        tx = x(tenure.get("from") or start)
        out.append(f'<line x1="{tx:.1f}" y1="18" x2="{tx:.1f}" y2="{height - 4}" stroke="#bbb" stroke-dasharray="2,3"/>'
                   f'<text x="{tx + 2:.1f}" y="26" font-size="9" fill="#666">-{int(tenure.get("n") or 0):03d}</text>')
    for i, lane in enumerate(lanes):
        y = TOP + i * ROW
        out.append(f'<text x="4" y="{y + 12}" font-size="10">{escape(str(lane.get("name") or ""))[:34]}</text>')
        for leg in lane.get("legs") or []:
            a = x(leg.get("dispatched") or start)
            b = x(max(float(leg.get("landed") or end), float(leg.get("dispatched") or start) + 60))
            status = leg.get("status") or "dispatched"
            label = f"merge {leg['merge']}" if leg.get("merge") is not None else f"Leg {leg.get('n')}"
            out.append(f'<rect x="{a:.1f}" y="{y + 2}" width="{max(1.5, b - a):.1f}" height="{ROW - 5}" rx="2" '
                       f'fill="{COLOURS.get(status, "#9e9e9e")}"><title>{escape(label)} · {escape(str(leg.get("socket")))}'
                       f' · {escape(status)}</title></rect>')
    out.append("</svg>")
    return "".join(out)


def _mt(ts) -> str:
    return datetime.fromtimestamp(float(ts), timezone.utc).strftime("%Y-%m-%dT%H:%M")


def mermaid(shape: dict) -> str:
    """The shape as Mermaid gantt text (UTC): a section per line, a bar per leg, the Conductors as milestones."""
    _, end = _span(shape)
    out = ["gantt", "  dateFormat YYYY-MM-DDTHH:mm", "  axisFormat %H:%M", "  todayMarker off",
           f"  title {shape.get('program') or ''} as it ran (UTC)", "  section Conductors"]
    for tenure in shape.get("tenures") or []:
        if tenure.get("from"):
            out.append(f"  -{int(tenure.get('n') or 0):03d} :milestone, {_mt(tenure['from'])}, 0m")
    tags = {"done": "done, ", "partial": "crit, ", "running": "active, ", "dispatched": "active, "}
    i = 0
    for lane in shape.get("lanes") or []:
        out.append(f"  section {str(lane.get('name') or '')[:34]}")
        for leg in lane.get("legs") or []:
            i += 1
            stop = max(float(leg.get("landed") or end), float(leg.get("dispatched") or 0) + 60)
            label = f"merge {leg['merge']}" if leg.get("merge") is not None else f"Leg {leg.get('n')}"
            out.append(f"  {label} :{tags.get(leg.get('status') or '', '')}g{i}, {_mt(leg['dispatched'])}, {_mt(stop)}")
    return "\n".join(out)
