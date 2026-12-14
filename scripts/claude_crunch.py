"""Dan's Claude-less days: the one committed switch file for standing and automatic seats.

`config/claude-crunch.json` holds every temporary switch of a crunch (the first: 2026-12-08 to Sunday 2026-12-13,
Plan 1 [ap:Y95RQ2]). It is read at use time from the newest published main (`published_source.latest_published_root`),
never from a checkout or a worktree, so a push is live at the next start of every `oc.sh` caller without a restart;
a resident process that runs its startup snapshot (the Manager App's Boom bridge, the engine keeper) keeps its own
code until it is restarted. Nothing here is an admission gate: no file, an unreadable file or a line that is not
there means "as before", and a failed read is an empty policy.

    seat_ladders         RETIRED and ignored: the boom's ladder crunches live in engine.sqlite3 as
                         `crunch_overlay:boom` rows (`oc.sh room allocator ladders`), and `ladders` reads them
    desk_reports_auto    false while a Desk finish starts no automatic report writer (`desk_reports_auto`)
    memory_seats         temporary registered quick-agent choices below the memory user's overlay
    sealed_models        standing, selector and checker choices for the public stateless stopgap
    sealed_opencode      true enables that public route; absent keeps the unchanged Claude writer
"""
from __future__ import annotations

import json
from pathlib import Path
import sys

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
#   comment=The boom's ladders as engine.sqlite3 has them: one read-only Room.allocator_ladders(overlay_scope="boom", resolved=True) supplies every ladder the crunch overlay replaces (its three tiers replace the page's, its company_facing order is preserved from the global ladder), merged over the caller's page mapping so every other ladder is as read; a retired file seat_ladders is one stderr deprecation and is never applied, and an absent or unadmitted store returns the page unchanged.,
# ]
def ladders(page: dict | None = None) -> dict:
    """The page's ladders with the typed `crunch_overlay:boom` ladders applied: each named ladder takes the
    overlay's three tiers, keeps its own other keys and the engine's company-facing order."""
    page = dict(page or {})
    settings = policy()
    if "seat_ladders" in settings:
        print("⚠️ claude_crunch: config/claude-crunch.json 'seat_ladders' is deprecated and ignored; manage boom "
              "overlays with `oc.sh room allocator ladders --scope crunch_overlay:boom` (set or remove).",
              file=sys.stderr)
    resolved = _boom_ladders()
    if not resolved:
        return page
    out = dict(page)
    for name, entry in resolved.items():
        if not isinstance(entry, dict):
            continue
        current = page.get(name) if isinstance(page.get(name), dict) else {}
        merged = {key: value for key, value in current.items() if key not in TIERS}
        merged.update({tier: list(entry.get(tier) or ()) for tier in TIERS})
        if entry.get("company_facing"):
            merged["company_facing"] = list(entry["company_facing"])
        out[name] = merged
    return out


def _engine_answer(**kwargs) -> dict | None:
    """One read-only Room.allocator_ladders answer, or None when the engine cannot be read or admitted."""
    room = None
    try:
        from engine.room import Room
        room = Room.open()
        return room.allocator_ladders(**kwargs)
    except Exception:  # noqa: BLE001 - an absent or unadmitted store is the page's answer, never a refusal
        return None
    finally:
        if room is not None:
            try:
                room.store.close()
            except Exception:  # noqa: BLE001 - an already-closed reader closes nothing
                pass


def _boom_ladders() -> dict | None:
    """The resolved boom overlay ladders, or None when engine.sqlite3 holds no enabled crunch_overlay:boom row."""
    if not _has_boom_overlay():
        return None
    answer = _engine_answer(overlay_scope="boom", resolved=True)
    if not isinstance(answer, dict) or answer.get("error") or answer.get("ok") is False:
        return None
    data = answer.get("data") if isinstance(answer.get("data"), dict) else {}
    return data.get("ladders") if isinstance(data.get("ladders"), dict) else {}


def _has_boom_overlay() -> bool:
    """Whether engine.sqlite3 holds any enabled `crunch_overlay:boom` ladder row."""
    answer = _engine_answer(overlay_scope=None, resolved=False)
    if not isinstance(answer, dict) or answer.get("error") or answer.get("ok") is False:
        return False
    data = answer.get("data") if isinstance(answer.get("data"), dict) else {}
    return any(isinstance(row, dict) and row.get("scope_kind") == "crunch_overlay"
               and row.get("scope_key") == "boom" and row.get("enabled")
               for row in data.get("items") or ())


def source(as_read: str | None) -> str | None:
    """The ladders' provenance for a run record: the page's source and, when the typed overlay is in force, its scope."""
    return f"{as_read or 'engine.sqlite3'} · crunch_overlay:boom" if _has_boom_overlay() else as_read


def desk_reports_auto() -> bool:
    """False only while the file says `"desk_reports_auto": false`: a Desk finish then still enrolls its run's owed
    reports but starts no writer, and the bare `oc.sh desk explain --write-report` (the owed backlog) waits; named
    ruling ids are asked for and still write."""
    return policy().get("desk_reports_auto") is not False


def sealed_model(role: str, default: str) -> str:
    """A temporary sealed-call model below explicit flags and environment values."""
    settings = policy()
    if settings.get("sealed_opencode") is not True:
        return default
    values = settings.get("sealed_models")
    value = values.get(role) if isinstance(values, dict) else None
    return value.strip() if isinstance(value, str) and value.strip() else default
