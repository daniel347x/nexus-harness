"""Dan's Claude-less days: the one committed switch file for standing and automatic seats.

`config/claude-crunch.json` holds every temporary switch of a crunch (the first: 2026-12-08 to Sunday 2026-12-13,
Plan 1 [ap:Y95RQ2]). It is read at use time from the newest published main (`published_source.latest_published_root`),
never from a checkout or a worktree, so a push is live at the next start of every `oc.sh` caller without a restart;
a resident process that runs its startup snapshot (the Manager App's Boom bridge, the engine keeper) keeps its own
code until it is restarted. Nothing here is an admission gate: no file, an unreadable file or a line that is not
there means "as before", and a failed read is an empty policy.

    seat_ladders         role ladders of the seat ladders page [ap:UM3CSW] replaced whole for the crunch
                         (`ladders`): the boom's seat choice then runs unchanged on them
    desk_reports_auto    false while a Desk finish starts no automatic report writer (`desk_reports_auto`)
    memory_seats         temporary registered quick-agent choices below the memory user's overlay
    sealed_models        standing, selector and checker choices for the public stateless stopgap
    sealed_opencode      true enables that public route; absent keeps the unchanged Claude writer
"""
from __future__ import annotations

import json
from pathlib import Path

FILE = Path("config") / "claude-crunch.json"
SOURCE = "config/claude-crunch.json"
TIERS = ("preferred", "acceptable", "last_resort")   # the seat-ladders/1 tiers, as oc_seat_posture.TIERS names them


def _published() -> dict:
    from published_source import latest_published_root
    path = latest_published_root(__file__) / FILE
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


_read = _published   # the test suite replaces it: no test reads the published tree for its policy


# @beacon[
#   id=claude-crunch@policy,
#   slice_labels=opc-boom,opc-memory,opc-runtime-code,
#   kind=ast,
#   comment=Read config/claude-crunch.json from the newest published main at use time (Dan's temporary switches for a Claude-less crunch); an absent unreadable or non-object file is an empty policy and never an admission gate.,
# ]
def policy() -> dict:
    """The crunch file's mappings, or {} when there is none, it cannot be read, or it is not a JSON object."""
    try:
        data = _read()
    except Exception:  # noqa: BLE001 — a switch that cannot be read never stops a launch
        return {}
    return data if isinstance(data, dict) else {}


# @beacon[
#   id=claude-crunch@ladders,
#   slice_labels=opc-boom,opc-allocator,
#   kind=ast,
#   comment=The seat ladders as the crunch file has them: each role ladder its seat_ladders names loses the page's three tiers and takes the file's (including Neon boom rungs when listed), keeping the page ladder's other keys (its company_facing order); every other ladder, and the whole mapping when it names none, is as read.,
# ]
def ladders(page: dict | None) -> dict:
    """The `seat_ladders` mapping with each ladder the crunch file names replaced: its three tiers are the file's
    (a tier it leaves out is empty), its other keys stay (the company-facing order the no-Chinese rule reads)."""
    page = dict(page or {})
    overlay = policy().get("seat_ladders")
    if not isinstance(overlay, dict):
        return page
    for name, tiers in overlay.items():
        clean = {}
        for tier in TIERS:
            listed = tiers.get(tier) if isinstance(tiers, dict) else None
            listed = [listed] if isinstance(listed, str) else listed if isinstance(listed, (list, tuple)) else []
            clean[tier] = [seat.strip() for seat in listed if isinstance(seat, str) and seat.strip()]
        if not any(clean.values()):
            continue   # a line with no seat changes nothing
        current = page.get(name) if isinstance(page.get(name), dict) else {}
        page[name] = {**{key: value for key, value in current.items() if key not in TIERS}, **clean}
    return page


def source(as_read: str | None) -> str | None:
    """The ladders' provenance for a run record: the page's source, then the crunch file when it replaced a ladder."""
    return f"{as_read or 'no ladder'} · {SOURCE}" if ladders({}) else as_read


def desk_reports_auto() -> bool:
    """False only while the file says `"desk_reports_auto": false`: a Desk finish then still enrolls its run's owed
    reports but starts no writer, and the bare `oc.sh desk explain` (the owed backlog) waits; named ruling ids are
    asked for and still write."""
    return policy().get("desk_reports_auto") is not False


def sealed_model(role: str, default: str) -> str:
    """A temporary sealed-call model below explicit flags and environment values."""
    settings = policy()
    if settings.get("sealed_opencode") is not True:
        return default
    values = settings.get("sealed_models")
    value = values.get(role) if isinstance(values, dict) else None
    return value.strip() if isinstance(value, str) and value.strip() else default
