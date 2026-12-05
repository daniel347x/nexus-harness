"""The boom's program search: `oc.sh view --find QUESTION` names zero, one or a few programs.

Dan describes a program he ran ("a couple of weeks ago, the one about …"); the answer is the programs he may mean,
each as a NOW-like row with the commands to look closer. Programs, full and quick, and the result pages of Manager
forks (🍴 Result · …, 🚜 Forklift · …); a Manager-direct quick seat or helper has neither and is never indexed.

The index, local and deterministic, one line per program (program_index) or fork result (result_index), newest
activity first:
  * History's units (the oc_history archive, read-only): every program since the archive began, its trimmed ones
    included: first and last activity, conversations and how many were trimmed, its Conductor's title and Manager
    session. A program whose live sessions were trimmed is found here.
  * the local 📇 card store (ProgramCards): title, quick or full, Purpose, Result, Owed.
  * the last seven days of live sessions (oc_view_now.window_inventory and program_rows): running and needs-you,
    and the programs History has not archived yet.
  * Workflowy's program roots: every `#prog-root` under the Manager Sessions Dock, live and archived (one render
    with include_archives, kept six hours; --refresh renews it): the root title, 📦 archived or live, its Manager
    session. Quick or full is the card's alone (the one authority's answer at its last write), else UNKNOWN: a root
    title's words never decide it ([ap:72T3YU]).
  * the seal ledger and the program stars, for the same four-group rule the NOW list uses (program_cards.group).
  * the forks' result pages: one sift of the MANAGER SESSIONS lens by title, live and archived, notes included (kept
    six hours like the root titles): each page's Manager session, ROUTE, `Programs:` lines and its human child's
    first lines, dated by History's record of the fork. Kept apart from program_index, whose other callers (the
    NOW list's trimmed rows, usage names) never see a result page.

The search (start_find) writes the index and the fixed prompt (find_prompt), captures one socket
(`🔎 Boom find · …`, untagged) in the caller's Manager-Session Dock and starts one programless quick seat, the
finder: default quick-ds41go-flash (DeepSeek on OpenCode Go), --find-agent AGENT or OC_VIEW_FIND_AGENT; a start
refusal falls back once to quick-ds41-flash (the same model on OpenRouter); under the no-Chinese rule the finder is
quick-haiku55-high, falling back to quick-sol61-medium. The finder answers from the index when it can and digs
(sift, search, cards; archives included) only when it cannot, writing `match [ap:CORE] · why` lines to its answer
file. run_find waits for it (--wait, default 540 s, a Manager's own foreground wait 30 s; past it, one
--wait-on line and exit 0 for a proven Manager, 2 for other callers; a Manager re-arms in the background), renders each match
from the index, and keeps the answer: the same question within the hour shows it again, --refresh searches anew.
Receipts live in STATE, run files (the index, the answer, the finder's log) in SCRATCH; both are swept after a week.
"""
from __future__ import annotations

import asyncio
import contextlib
import fcntl
import hashlib
import json
import os
import re
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

STATE = Path.home() / ".local/state/opencode-companion/view-find"
SCRATCH = Path("/mnt/e/__daniel347x/__Dan_Root/__repos/oc-scratch/opencode-companion/boom-find")
DEFAULT_FIND_AGENT = "quick-ds41go-flash"
FIND_AGENT_ENV = "OC_VIEW_FIND_AGENT"
NO_CHINESE_FIND_AGENT = "quick-haiku55-high"
# One start fallback when the start itself is refused (CAST [ap:DDXU5A]'s outage order), never a second.
START_FALLBACK = {"quick-ds41go-flash": "quick-ds41-flash", "quick-haiku55-high": "quick-sol61-medium"}
MANAGER_SESSIONS = "adee3c89"     # every program root lives under this Dock (the program-sifting lens's root)
CARD_LENS = '{"tags": ["prog-card"], "root": "adee3c89"}'
ROOT_LENS = '{"tags": ["prog-root"], "root": "adee3c89"}'
PROGRAMS_LENS = "1b629c25"        # PROGRAMS for *SIFTING* by AGENT …: every node of every program
HUMAN_LENS = "fe91e78a"           # PROGRAMS for *HUMAN REPORTS* …: the 🗣️ For the human accounts
SESSIONS_LENS = "44437d2a"        # MANAGER SESSIONS for *SIFTING* …: every session Dock, its programs left out
RESULTS_QUERY = "(🍴 Result|🚜 Forklift|🗣️ For the human) · "   # a fork's result page and its human child, by title
ROOTS_SECONDS = 6 * 3600          # Workflowy root titles reused this long; --refresh renews them
REUSE_SECONDS = 3600              # the same question within the hour shows the stored answer
KEEP_SECONDS = 7 * 86400          # receipts and run files swept after a week
SWEEP_SECONDS = 6 * 3600
LIVE_DAYS = 7                     # live sessions scanned for running and needs-you programs
RECENT_DAYS = 7                   # the index head the finder reads whole ("more likely in the last week")
MATCHES_MAX = 5
WAIT_DEFAULT = 540
CROP = {"title": 160, "purpose": 240, "result": 160, "owed": 100, "reason": 300, "human": 240, "programs": 200}
EASTERN = ZoneInfo("America/New_York")
TERMINAL = ("ready", "failed")
GLYPH = {"running": "▶", "needs_you": "✋", "paused": "⏸", "finished": "✓"}   # ⏸ is paused only (U03 §5.5)
_AP = re.compile(r"\[ap:([A-Za-z0-9]{6})\]")
_CONDUCTOR_PREFIX = re.compile(r"^\[ap:[A-Za-z0-9]+\]-\d+\s*[·:\-–—]\s*")
_HEADING = re.compile(r"^(#+) \[[0-9a-f]+\] (.*)$")
_METRICS = re.compile(r"\s+▸\S* · desc:.*$")
_MATCH = re.compile(r"^\W*match\s+\[ap:([A-Za-z0-9]{6})\]\s*[·:\-–—]?\s*(.*)$", re.I)
_NONE = re.compile(r"^\W*none\b\s*[·:\-–—]?\s*(.*)$", re.I)
_TAGS = re.compile(r"(?:\s+#[\w-]+)+\s*$")
_RESULT_TITLE = re.compile(r"^(?:\[ap:([A-Za-z0-9]{6})\]\s*)?((?:📦\s*)*)(🍴 Result|🚜 Forklift) · (.+)$")
_HUMAN_TITLE = re.compile(r"^(?:\[ap:([A-Za-z0-9]{6})\]\s*)?(?:📦\s*)*🗣️ For the human · ")
_ROW = re.compile(r"^\[([0-9a-f-]{36})\]\s+\[W[GS]-([\d.]+)\s*\]\s*[⦿•]\s+(.*)$")
_STUB = re.compile(r"Created by (forklift|quick fork worker) \"(.*?)\" \(((?:cc-|ses_)[^)\s]+)\)")
_WORKER = re.compile(r"(?m)^Worker:\s*((?:cc-|ses_)[^\s·]+)\s*·\s*(?:\S+\s+)?of Manager-Session-(\d+(?:-[a-z])?)")


def crop(text, width) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= width else text[:width - 1].rstrip() + "…"


def day(ms, *, short=False) -> str | None:
    if not isinstance(ms, (int, float)) or ms <= 0:
        return None
    return datetime.fromtimestamp(ms / 1000, EASTERN).strftime("%m-%d" if short else "%Y-%m-%d")


def conductor_title(title) -> str:
    """'[ap:X]-001 · ⚡ The title' (or '- The title') → 'The title'."""
    return re.sub(r"^⚡\s*", "", _CONDUCTOR_PREFIX.sub("", str(title or "").strip())).strip()


def manager_session(value) -> str | None:
    """'057', 57 or 'Manager-Session-255-b' → '57' / '255-b'; anything else None."""
    found = re.search(r"(\d+)(-[a-z])?\s*$", str(value or "").strip(), re.I)
    return f"{int(found.group(1))}{(found.group(2) or '').lower()}" if found else None


def _ms_number(entry) -> int:
    found = re.match(r"\d+", str(entry.get("ms") or ""))
    return int(found.group()) if found else 0


# ----------------------------------------------------------------------------- the index: sources

def history_programs(con) -> dict:
    """core → History's facts for every archived program unit: dates, conversations (and how many were trimmed),
    seal, its Conductor's title and Manager session. Read-only; quick seats outside programs are not units here."""
    out = {}
    for core, first, last, conversations, sealed_at, seal in con.execute(
            "SELECT program_core, first_at, last_at, sessions, sealed_at, seal FROM units "
            "WHERE kind = 'program' AND program_core IS NOT NULL"):
        out[core] = {"first": first, "last": last, "conversations": conversations or 0, "trimmed": 0,
                     "sealedAt": sealed_at, "seal": seal, "title": None, "ms": None}
    for core, title, ms, role, pruned in con.execute(
            "SELECT program_core, title, manager_session, role, pruned_at FROM sessions "
            "WHERE program_core IS NOT NULL ORDER BY created_at"):
        entry = out.get(core)
        if entry is None:
            continue
        entry["trimmed"] += 1 if pruned else 0
        entry["ms"] = entry["ms"] or manager_session(ms)
        if role == "conductor" and title and not entry["title"]:
            entry["title"] = conductor_title(title)
        entry.setdefault("anyTitle", conductor_title(title) if title else None)
    for entry in out.values():
        entry["title"] = entry["title"] or entry.pop("anyTitle", None)
        entry.pop("anyTitle", None)
    return out


def read_history() -> tuple[dict, str | None]:
    import oc_history
    import oc_history_settings
    try:
        con = oc_history.open_archive(oc_history_settings.load().archive_path, readonly=True)
        if con is None:
            return {}, "History archive not found: trimmed programs left out"
        try:
            return history_programs(con), None
        finally:
            con.close()
    except Exception as error:  # noqa: BLE001 — a missing source is said in the index, never fatal
        return {}, f"History unavailable ({crop(error, 160)}): trimmed programs left out"


def parse_roots(text: str) -> dict:
    """core → {title, archived, ms} for every `#prog-root` heading of a headings-only lens render, its Manager session
    from the nearest `Manager-Session-NNN` ancestor heading. The renderer marks archived nodes 📦. A heading's words
    never say quick or full ([ap:72T3YU]: the root note's policy decides, which this render does not read)."""
    from program_cards import program_title
    out, stack = {}, []
    for line in str(text or "").splitlines():
        heading = _HEADING.match(line)
        if not heading:
            continue
        depth, name = len(heading.group(1)), _METRICS.sub("", heading.group(2)).strip()
        stack = stack[:depth - 1] + [name]
        if not re.search(r"(?:^|\s)#prog-root(?:\s|$)", name):
            continue
        ap = re.match(r"\[ap:([A-Za-z0-9]{6})\]\s*", name)
        if not ap:
            continue
        rest = name[ap.end():]
        archived = rest.startswith("📦")
        rest = re.sub(r"^📦\s*", "", rest)
        ms = next((m.group(1) for m in (re.search(r"Manager-Session-(\d+)", t) for t in reversed(stack[:-1])) if m), None)
        out[ap.group(1).upper()] = {"title": program_title(rest), "archived": archived, "ms": manager_session(ms)}
    return out


async def read_roots(wf, *, refresh=False, now=None) -> tuple[dict, str | None]:
    """Every program root's title, live and archived: one lens render with include_archives (about 15 s at 500
    programs), kept ROOTS_SECONDS in STATE/roots.json. A failed render keeps an older copy, or says it is missing."""
    now = time.time() if now is None else now
    path = STATE / "roots.json"
    cached = _load(path) or {}
    if not refresh and cached.get("roots") and now - (cached.get("at") or 0) < ROOTS_SECONDS:
        return cached["roots"], None
    try:
        text = await wf.call("slice_group", "render", {"lens": {"tags": ["prog-root"], "root": MANAGER_SESSIONS},
                                                       "headings_only": True, "include_archives": True})
        roots = parse_roots(text if isinstance(text, str) else json.dumps(text))
        if not roots:
            raise RuntimeError("the render listed no program root")
        _save(path, {"at": now, "roots": roots})
        return roots, None
    except Exception as error:  # noqa: BLE001
        if cached.get("roots"):
            return cached["roots"], f"Workflowy root titles from {day(cached['at'] * 1000)} (render failed: {crop(error, 120)})"
        return {}, f"Workflowy root titles unavailable ({crop(error, 160)})"


def cached_roots() -> dict:
    """The root titles read_roots last kept, whatever their age, for a reader that makes no Workflowy call."""
    return (_load(STATE / "roots.json") or {}).get("roots") or {}


# ----------------------------------------------------------------------------- fork result pages

def page_title(name) -> tuple[str, str, str, bool] | None:
    """A node name → (core or '', kind fork|forklift, title, archived) when it is a fork's result page, else None."""
    found = _RESULT_TITLE.match(_TAGS.sub("", str(name or "").strip()))
    if not found:
        return None
    return ((found.group(1) or "").upper(), "forklift" if found.group(3) == "🚜 Forklift" else "fork",
            found.group(4).strip(), "📦" in found.group(2))


def human_text(note) -> str:
    """A 🗣️ For the human note without its closing `Full record → [ap:…]` line."""
    return re.sub(r"\n*Full record →[^\n]*\s*$", "", str(note or "")).strip()


def page_facts(note) -> dict:
    """What a result page's own note says (oc_seat.fork_receipt_stub, then `seat report`'s report): the fork's id and
    kind from the stub (else the Worker line), its Manager session, ROUTE, the `Programs:` lines and the human
    child's handle. A page holding only its stub is a fork that died before reporting."""
    note = str(note or "")
    stub, worker = _STUB.search(note), _WORKER.search(note)
    route = re.search(r"(?m)^ROUTE:\s*(.+)$", note)
    human = re.search(r"(?m)^For the human →\s*(\[ap:[A-Za-z0-9]{6}\])", note)
    programs, block = [], re.search(r"(?m)^Programs:[ \t]*\n((?:[ \t]*\n)*(?:- .*\n?)+)", note)
    for line in (block.group(1) if block else "").splitlines():
        if line.startswith("- "):
            programs.append(" ".join(line[2:].split()))
    report = bool(re.sub(r"^\s*Created by [^\n]*", "", note).strip())
    return {"fork": (stub and stub.group(3)) or (worker and worker.group(1)) or None,
            "ms": manager_session(worker.group(2)) if worker else None,
            "route": route.group(1).strip() if route else None, "programs": programs,
            "humanHandle": human.group(1) if human else None, "reported": report}


def split_row(text) -> tuple[str, str]:
    """A JSON render row's text → (name, note): the note is the trailing `[…]`, its newlines written `\\n`. The first
    ` [` that does not open an `[ap:CORE]` token starts it."""
    text = str(text or "").rstrip()
    if text.endswith("]"):
        for found in re.finditer(r" \[", text):
            if not re.match(r"ap:[A-Za-z0-9]{6}\]", text[found.end():]):
                return text[:found.start()].strip(), text[found.end():-1].replace("\\n", "\n")
    return text.strip(), ""


def parse_results(rows) -> dict:
    """core → one fork result page from the MANAGER SESSIONS sift's JSON rows (`[uuid] [WG-path] • name [note]`):
    title, kind, archived, Manager session (its Worker line, else the nearest session heading above it), the fork's
    id, ROUTE, `Programs:` lines and its `🗣️ For the human` child's handle and text."""
    out, paths = {}, {}
    for row in rows or []:
        found = _ROW.match(str(row))
        if not found:
            continue
        uuid, path = found.group(1), tuple(found.group(2).split("."))
        name, note = split_row(found.group(3))
        session = re.match(r"^(?:📦\s*)*Manager-Session-(\d+(?:-[a-z])?)\b", name)
        if session:
            paths[path] = {"ms": manager_session(session.group(1))}
            continue
        page = page_title(name)
        if page and page[0]:
            core, kind, title, archived = page
            ms = next((paths[path[:i]]["ms"] for i in range(len(path) - 1, 0, -1)
                       if (paths.get(path[:i]) or {}).get("ms")), None)
            facts = page_facts(note)
            out[core] = {"core": core, "uuid": uuid, "kind": kind, "title": title, "archived": archived,
                         **facts, "ms": facts["ms"] or ms, "human": None}
            paths[path] = {"page": core}
            continue
        parent = paths.get(path[:-1]) or {}
        human = _HUMAN_TITLE.match(name)
        if human and parent.get("page") in out and out[parent["page"]]["human"] is None:
            page = out[parent["page"]]
            page["human"] = human_text(note)
            page["humanHandle"] = page["humanHandle"] or (f"[ap:{human.group(1).upper()}]" if human.group(1) else None)
    return out


async def read_results(wf, *, refresh=False, now=None) -> tuple[dict, str | None]:
    """Every fork result page under the Manager Sessions Dock, live and archived, found by title (so the untagged
    pages from before F1 count too): one sift of the MANAGER SESSIONS lens with include_archives, notes included (the
    page's own report and its human child), kept ROOTS_SECONDS in STATE/results.json like the root titles."""
    now = time.time() if now is None else now
    path = STATE / "results.json"
    cached = _load(path) or {}
    if not refresh and cached.get("pages") is not None and now - (cached.get("at") or 0) < ROOTS_SECONDS:
        return cached["pages"], None
    try:
        reply = await wf.call("slice_group", "sift", {
            "lens": SESSIONS_LENS, "query": RESULTS_QUERY, "query_mode": "regex", "match_scope": "name",
            "tier": "headings", "headings_only": False, "include_archives": True, "as_markdown": False})
        data = json.loads(reply) if isinstance(reply, str) else reply
        if not isinstance(data, dict) or data.get("success") is False:
            raise RuntimeError(crop(json.dumps(data, ensure_ascii=False) if isinstance(data, dict) else data, 200))
        pages = parse_results(data.get("preview_tree") or [])
        _save(path, {"at": now, "pages": pages})
        return pages, None
    except Exception as error:  # noqa: BLE001
        if cached.get("pages") is not None:
            return cached["pages"], f"fork result pages from {day(cached['at'] * 1000)} (sift failed: {crop(error, 120)})"
        return {}, f"fork result pages unavailable ({crop(error, 160)})"


def cached_results() -> dict:
    """The result pages read_results last kept, whatever their age, for a reader that makes no Workflowy call."""
    return (_load(STATE / "results.json") or {}).get("pages") or {}


def fork_dates(con, forks) -> dict:
    """fork id → (first, last) activity in ms from History's sessions (read-only; a fork History has not kept is
    missing)."""
    forks, out = [f for f in dict.fromkeys(forks) if f], {}
    for start in range(0, len(forks), 500):
        chunk = forks[start:start + 500]
        for sid, created, last in con.execute(
                f"SELECT id, created_at, last_at FROM sessions WHERE id IN ({','.join('?' * len(chunk))})", chunk):
            out[sid] = (created, last)
    return out


def read_fork_dates(forks) -> dict:
    import oc_history
    import oc_history_settings
    try:
        con = oc_history.open_archive(oc_history_settings.load().archive_path, readonly=True)
        if con is None:
            return {}
        try:
            return fork_dates(con, forks)
        finally:
            con.close()
    except Exception:  # noqa: BLE001 — an undated row is still a row
        return {}


# @beacon[
#   id=oc-view-find@result_index,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=--find's rows for Manager forks: one per 🍴 Result / 🚜 Forklift page (live or archived) with its Manager session, History dates by fork id, title, ROUTE, its human child's first lines and its Programs lines. A list of its own beside program_index, so NOW and usage never see one.,
# ]
def result_index(pages, dates, *, since_ms=None) -> list[dict]:
    """Index entries for fork result pages (type `result`), newest activity first; dates come from History by the
    fork's id, and a page History has not dated sorts last."""
    entries = []
    for core, page in (pages or {}).items():
        first, last = (dates or {}).get(page.get("fork") or "", (None, None))
        if since_ms and (not last or last < since_ms):
            continue
        state = (f"ROUTE {page['route']}" if page.get("route") else "reported" if page.get("reported")
                 else "no report: the fork died before writing one")
        entries.append({
            "core": core, "handle": f"[ap:{core}]", "type": "result", "kind": f"{page.get('kind') or 'fork'} result",
            "title": page.get("title") or "(untitled)", "ms": page.get("ms"), "first": first, "last": last,
            "fork": page.get("fork"), "state": state, "where": "page 📦 archived" if page.get("archived") else "page live",
            "group": "finished", "human": (page.get("human") or "").strip(), "humanHandle": page.get("humanHandle"),
            "programs": list(page.get("programs") or [])})
    entries.sort(key=lambda e: (e["last"] is None, -(e["last"] or 0), -_ms_number(e), e["core"]))
    return entries


def merged_index(programs, results) -> list[dict]:
    """Programs and fork results in one list, newest activity first, undated last (the index file's order)."""
    return sorted(list(programs) + list(results),
                  key=lambda e: (e.get("last") is None, -(e.get("last") or 0), -_ms_number(e), e["core"]))


def live_programs(days=LIVE_DAYS) -> tuple[dict, list]:
    """core → the NOW classification of every program with a session in the last `days`, on both backends."""
    from oc_view_now import program_kind, program_rows, window_inventory
    try:
        window = window_inventory(time.time() * 1000 - days * 86_400_000)
        rows = program_rows(window)
    except Exception as error:  # noqa: BLE001
        return {}, [f"live sessions unavailable ({crop(error, 160)}): running programs show their last known state"]
    out = {}
    for row in rows:
        found = _AP.search(row.handle or "") if row.kind == "program" else None
        if not found:
            continue
        members = getattr(row.entry, "members", []) or []
        created = [(s.get("time") or {}).get("created") for s in members]
        out[found.group(1).upper()] = {"group": row.group, "reason": row.reason, "updated": row.updated or None,
                             "first": min((c for c in created if c), default=None), "busy": len(row.busy),
                             "title": row.title, "kind": program_kind(row.card)}
    return out, list(window.notes)


# ----------------------------------------------------------------------------- the index: one entry per program

def _state(card, sealed, sealed_at, live, group_reason) -> str:
    parts = []
    if live and live.get("busy"):
        parts.append("running now")
    result = (card or {}).get("result") or {}
    if result.get("state"):
        parts.append({"done": "done", "halted": "halted", "running": "in progress"}[result["state"]])
    elif card and card.get("purpose"):
        parts.append("no Result yet")
    if sealed:
        parts.append(("sealed" if sealed == "completed" else "sealed (stopped)")
                     + (f" {day(sealed_at, short=True)}" if day(sealed_at) else ""))
    elif not (live and live.get("busy")):
        parts.append("unsealed")
    if group_reason and group_reason[0] == "needs_you" and not group_reason[1].startswith("owed"):
        parts.append("needs you: " + crop(group_reason[1], 60))
    elif group_reason and group_reason[0] == "paused":
        parts.append("⏸ " + crop(group_reason[1], 60))
    return " · ".join(parts)


def _where(history, live, root, roots_known) -> str:
    parts = []
    if history:
        total, trimmed = history.get("conversations") or 0, history.get("trimmed") or 0
        parts.append("conversations trimmed" if total and trimmed >= total else
                     f"{trimmed} of {total} conversations trimmed" if trimmed else "conversations live")
    elif live:
        parts.append("conversations live")
    if root:
        parts.append("root 📦 archived" if root.get("archived") else "root live")
    elif roots_known:
        parts.append("no root under Manager Sessions")
    return " · ".join(parts)


# @beacon[
#   id=oc-view-find@program_index,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=The find index merges History (including trimmed programs), cards, the last week's session evidence and live or archived root titles. Kind is the card's recorded kind, else unknown (shown UNKNOWN; never a title's words, never a fresh Meta read per program); seals, stars and Program Core's pause (program_cards.pauses, one index read: a paused program's group is paused ⏸, Needs you ✋) refine the verdict. Newest activity first, undated roots last, with --since limiting the window. NOW reuses the index for its trimmed rows.,
# ]
def program_index(history, cards, live, roots, *, seals=None, pins=None, since_ms=None, roots_known=None) -> list[dict]:
    """Merge the sources into index entries, newest activity first (undated Workflowy-only roots last)."""
    from engine.meta.rules import lifecycle
    from program_cards import group, pauses
    from oc_view_now import program_kind
    seals, pins = seals or {}, pins or {}
    roots_known = bool(roots) if roots_known is None else roots_known
    entries = []
    everyone = set(history) | set(cards) | set(live) | set(roots)
    paused = pauses(sorted(everyone - set(live)))       # Program Core's pause, one read (live rows carry NOW's group)
    for core in everyone:
        h, c, l, w = history.get(core), cards.get(core), live.get(core), roots.get(core)
        card = c or {}
        purpose_at = ((card.get("purpose") or {}).get("at") or 0) * 1000 or None
        first = min((x for x in ((h or {}).get("first"), (l or {}).get("first"), purpose_at) if x), default=None)
        last = max((x for x in ((h or {}).get("last"), (l or {}).get("updated"), purpose_at,
                                ((card.get("result") or {}).get("at") or 0) * 1000) if x), default=None)
        if since_ms and (not last or last < since_ms):
            continue
        seal = seals.get(core)
        # Program Core's lifecycle over the index line and the card's typed seal request; History's own sealedAt
        # stands in for a line the index lacks (a trimmed program), an outcome with no request to read.
        life = (lifecycle(seal, request=card.get("seal_request")) if seal or not (h or {}).get("sealedAt")
                else "completed")
        sealed = life["sealed"] if isinstance(life, dict) else life
        sealed_at = (seal or {}).get("sealed_at") or (h or {}).get("sealedAt")
        mark = (pins.get("program:" + core) or {}).get("mark")
        if l:
            display, verdict = l["group"], ((l["group"], l.get("reason") or "") if l["group"] in ("needs_you", "paused")
                                            else None)
        else:
            verdict = group(c, live=False, quiet_since=(last / 1000) if last else None, sealed=life, mark=mark,
                            pause=paused.get(core))
            display = ("paused" if verdict[0] == "paused" else
                       "needs_you" if verdict[0] == "needs_you" and not verdict[1].startswith("owed") else "finished")
        owed = list(((card.get("owed") or {}).get("items")) or [])
        entries.append({
            "core": core, "handle": f"[ap:{core}]",
            "title": (w or {}).get("title") or card.get("title") or (l or {}).get("title") or (h or {}).get("title") or "(untitled)",
            "kind": program_kind(c) or (l or {}).get("kind"),   # the card's recorded kind, else unknown ([ap:72T3YU])
            "ms": (h or {}).get("ms") or (w or {}).get("ms"),
            "first": first, "last": last, "group": display, "sealed": sealed, "sealedAt": sealed_at,
            "reason": (l.get("reason") or "") if l else verdict[1],
            "state": _state(c, sealed, sealed_at, l, verdict),
            "where": _where(h, l, w, roots_known),
            "trimmed": bool(h and h.get("conversations") and h.get("trimmed", 0) >= h["conversations"] and not l),
            "card": bool(card.get("purpose")),
            "purpose": ((card.get("purpose") or {}).get("text") or "").strip(),
            "result": ((card.get("result") or {}).get("text") or "").strip(),
            "owed": owed})
    entries.sort(key=lambda e: (e["last"] is None, -(e["last"] or 0), -_ms_number(e), e["core"]))
    return entries


def span(entry) -> str:
    from oc_view_now import activity_text
    return activity_text(entry.get("first"), entry.get("last"), compact=True)


def index_line(entry) -> str:
    """One grep-friendly line: handle · kind · MS · dates · state · where · title ‖ Purpose ‖ Result ‖ Owed; a fork
    result's row: handle · fork|forklift result · MS · dates · ROUTE · its page · title ‖ For the human ‖ Programs."""
    head = [entry["handle"], entry.get("kind") or "UNKNOWN", f"MS-{entry['ms']}" if entry.get("ms") else "MS-?",
            span(entry), entry.get("state"), entry.get("where"), crop(entry["title"], CROP["title"])]
    line = " · ".join(part for part in head if part)
    if entry.get("type") == "result":
        if entry.get("human"):
            line += " ‖ For the human: " + crop(entry["human"], CROP["human"])
        if entry.get("programs"):
            line += " ‖ Programs: " + crop("; ".join(entry["programs"]), CROP["programs"])
        return line
    if entry.get("purpose"):
        line += " ‖ Purpose: " + crop(entry["purpose"], CROP["purpose"])
    if entry.get("result"):
        line += " ‖ Result: " + crop(entry["result"], CROP["result"])
    if entry.get("owed"):
        line += " ‖ Owed: " + crop(entry["owed"][0], CROP["owed"]) + (f" (+{len(entry['owed']) - 1})" if len(entry["owed"]) > 1 else "")
    return line


def recent_phrase(recent, results=0) -> str:
    """Where the last RECENT_DAYS days sit in the index file (its rows start on line 4)."""
    if not recent:
        return f"No program{' or fork result' if results else ''} was active in the last {RECENT_DAYS} days."
    return (f"Lines 4 to {recent + 3} are the {recent} programs{' and fork results' if results else ''} active in "
            f"the last {RECENT_DAYS} days.")


RESULT_LINE = ("A fork result's line (a Manager fork's 🍴 Result or 🚜 Forklift page, its own [ap:CORE]): handle · "
               "fork|forklift result · Manager session · first → last activity of the fork · its ROUTE · its page · "
               "title ‖ For the human (its account's first lines) ‖ Programs (the programs it engaged, resumed, created "
               "or was declined by; older pages have none).")


def index_text(entries, *, notes=(), since=None, now=None) -> tuple[str, int]:
    """The index file: three header lines, then one line per program or fork result. Returns (text, rows in the
    last RECENT_DAYS days)."""
    now = time.time() if now is None else now
    recent = sum(1 for e in entries if e.get("last") and e["last"] >= (now - RECENT_DAYS * 86400) * 1000)
    results = sum(1 for e in entries if e.get("type") == "result")
    dated = [e["last"] for e in entries if e.get("last")]
    header = [
        f"# Program index · {len(entries) - results} programs" + (f" and {results} fork results" if results else "")
        + (f" active in the last {since}" if since else "")
        + (f" · {day(min(dated))} → {day(max(dated))}" if dated else "") + " · newest activity first · built "
        + datetime.fromtimestamp(now, EASTERN).strftime("%Y-%m-%d %H:%M") + " EST",
        "# One line per program: handle · quick|full (UNKNOWN: no 📇 card records it) · Manager session · first → last "
        "activity · state · its conversations and Workflowy root · title ‖ Purpose ‖ Result ‖ Owed (its 📇 card, cropped; "
        "programs before 2026-10-28 have no card)."
        + (" " + RESULT_LINE if results else ""),
        "# " + recent_phrase(recent, results) + "".join(f" Note: {note}." for note in notes),
    ]
    return "\n".join(header + [index_line(e) for e in entries]) + "\n", recent


# ----------------------------------------------------------------------------- the finder: prompt, agent, launch

def find_prompt(question, *, index_path, answer_path, programs, recent, no_chinese=False, results=0) -> str:
    """The finder's fixed brief: the same words every time but for the paths, the counts and Dan's question. With
    fork results in the index, the finder may answer with a result page's [ap:CORE] as it answers with a program's."""
    launcher = str(Path(__file__).resolve().with_name("oc.sh"))
    return "\n\n".join([
        "You are a QUICK WORKER finding programs for Dan: the boom's program search (`oc.sh view --find`). "
        "You read and search; you never change anything.",
        "Dan's question, verbatim (JSON): " + json.dumps(question, ensure_ascii=False),
        ("Find what Dan means: zero, one or a few. A program, full or quick, with its own [ap:CORE] root; or a "
         "Manager fork's result page (🍴 Result or 🚜 Forklift), with its own [ap:CORE], when the work was done by "
         "a fork itself. When a fork launched a program, answer with the program, and with the fork's page too only "
         "when Dan may mean the fork's own work. Never a quick worker, helper or other Manager job."
         if results else
         "Find the programs Dan means: zero, one or a few. Programs only, full and quick, each with its own [ap:CORE] "
         "root; never a quick worker, fork, helper or Manager job."),
        f"1. The index: {index_path}. {programs} programs" + (f" and {results} fork results" if results else "")
        + ", one line each, newest activity first: handle · quick|full (UNKNOWN: no card records it) · "
        "Manager session · first → last activity · state · its conversations and Workflowy root · title ‖ Purpose ‖ "
        "Result ‖ Owed (from its 📇 card, cropped; programs before 2026-10-28 have no card). "
        + (RESULT_LINE + " " if results else "") + recent_phrase(recent, results)
        + (" Read them whole." if recent else "") + " For anything older or vaguer, search the file (case-insensitive) "
        "for the question's distinctive words and their likely synonyms, and read further down when that is not "
        "enough: Dan's memory of a program is often loose.",
        "2. Decide from the index when you can: a title or card that plainly matches. When nothing in it is even "
        "plausibly related (a subject this work never touched), answer none at once. Dig only when the index cannot "
        "decide (the question is about something that happened inside a program, or a card is missing or vague), and "
        "stop as soon as you can answer: at most four searches, about two minutes in all. These read-only tools reach "
        "live Workflowy and the export archives, a few seconds each:\n"
        f"   - the 📇 cards (Purpose, Result, Owed): slice_group verb sift, lens {CARD_LENS}, your query, "
        "include_archives: true;\n"
        f"   - everything inside every program (reports, specs, sockets, Ledgers): slice_group sift, lens \"{PROGRAMS_LENS}\", "
        "include_archives: true, max_nodes 30; tier 'headings' shows each hit under its program root (the [ap:…] "
        "heading carrying #prog-root);\n"
        f"   - the human-readable accounts: slice_group sift, lens \"{HUMAN_LENS}\", include_archives: true;\n"
        f"   - the program root titles: slice_group sift, lens {ROOT_LENS}, match_scope 'name', include_archives: true;\n"
        + (f"   - the forks' result pages and every Manager Session's own records (programs left out): slice_group "
           f"sift, lens \"{SESSIONS_LENS}\", include_archives: true, max_nodes 30; a result page's title starts "
           "🍴 Result or 🚜 Forklift;\n" if results else "") +
        f"   - one program: node read \"[ap:CORE]\" (an archived root is answered from its archive), or `bash {launcher} "
        "card \"[ap:CORE]\" --show`.\n"
        "   Last resort, only for words said inside a conversation that none of these found, and at most once: "
        f"`bash {launcher} search --grep \"TEXT\" --since 30d --max-hits 40`, in the foreground (it reads every "
        "conversation, live and in History, and can take minutes); session titles start with their program's [ap:CORE].",
        f"3. Answer in the file {answer_path} (UTF-8), one line per match, best first, at most {MATCHES_MAX}:\n"
        "   match [ap:CORE] · why it matches, in one plain sentence Dan can check\n"
        + ("   (a fork result's line takes its page's [ap:CORE], exactly as a program's takes its root's)\n"
           if results else "") +
        "or the single line `none · what you looked for, and why nothing fits`. Zero when nothing clearly matches; "
        "one when one match is obvious and nothing else is relevant; several only when more than one might be what "
        "Dan means. Never pad. Then put the same lines under ## Result in your own socket.",
        "Rules: read-only; write nothing but the answer file and your socket's Result. Start no helpers. Never message, "
        "steer or ask any program or session. No map or cache refresh, no restarts, no browser."
        + (" No Chinese model may run for this search (the no-Chinese rule)." if no_chinese else ""),
    ]) + "\n"


def find_agent_choice(value=None, *, no_chinese=False) -> str:
    """The finder: an explicit registered quick agent, else OC_VIEW_FIND_AGENT, else quick-ds41go-flash. An unknown
    name warns and uses the next default, never refuses; under the no-Chinese rule a Chinese-provider choice warns
    and becomes a non-Chinese one (the env agent when allowed, else quick-haiku55-high)."""
    import oc_view_research as research
    explicit, env = (value or "").strip(), (os.environ.get(FIND_AGENT_ENV) or "").strip()
    default = NO_CHINESE_FIND_AGENT if no_chinese else DEFAULT_FIND_AGENT
    if explicit and research._registered_quick(explicit):
        agent = explicit
    elif explicit:
        agent = env if research._registered_quick(env) else default
        print(f"⚠️  find agent {explicit!r} is not a registered quick agent; using {agent}", file=sys.stderr)
    elif env and research._registered_quick(env):
        agent = env
    else:
        if env:
            print(f"⚠️  find agent {env!r} is not a registered quick agent; using {default}", file=sys.stderr)
        agent = default
    if no_chinese and not research.non_chinese_agent(agent):
        safe = env if research.non_chinese_agent(env) else NO_CHINESE_FIND_AGENT
        print(f"⚠️  find agent {agent!r} is not allowed under the no-Chinese rule; using {safe}", file=sys.stderr)
        agent = safe
    return agent


def launch_finder(agent, *, socket, title, log_path, allocated=None, no_chinese=False):
    """Start the finder seat (launch stamp oc_view.find · MGR_TOOL.finder). A start refused before any session exists
    (quota 429/402, a 5xx, OpenCode unreachable) falls back once along START_FALLBACK; no launch whose model is not
    allow-listed starts under the no-Chinese rule. Returns (session id, launch facts)."""
    import oc_view_research as research
    seen = {}

    def start(launch):
        if no_chinese and not research.non_chinese_model(launch["model"]):
            raise SystemExit(f"{launch['agent']} ({launch['model']}) is not allowed under the no-Chinese rule; not started")
        def note(sid):
            seen["sid"] = sid
            if allocated:
                allocated(sid)
        return research._start_one(launch, socket=socket, title=title, log_path=log_path, allocated=note,
                                   launcher="oc_view.find", default_row="MGR_TOOL.finder")

    launch = research.research_launch(agent)
    try:
        sid = start(launch)
    except (SystemExit, Exception) as error:
        fallback = START_FALLBACK.get(agent)
        if seen.get("sid") or not fallback or not research._start_refusal(error) or not research._registered_quick(fallback):
            raise
        print(f"⚠️  {agent} refused at start ({crop(error, 160)}); falling back once to {fallback}", file=sys.stderr)
        launch = research.research_launch(fallback)
        sid = start(launch)
        launch["fallback"] = True
    launch.update(requested=agent, noChinese=bool(no_chinese))
    launch.setdefault("fallback", False)
    return sid, launch


# ----------------------------------------------------------------------------- receipts

def _load(path) -> dict | None:
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else None
    except (OSError, ValueError):
        return None


def _save(path, value) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temp = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        temp.write_text(json.dumps(value, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def receipt_path(run_id) -> Path:
    return STATE / "runs" / f"{run_id}.json"


def load_run(run_id) -> dict | None:
    return _load(receipt_path(run_id)) if re.fullmatch(r"find-[0-9a-f]{6,32}", str(run_id or "")) else None


def save_run(run, **changes) -> dict:
    run.update(changes)
    _save(receipt_path(run["runId"]), run)
    return run


@contextlib.contextmanager
def _locked(name):
    folder = STATE / "locks"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(folder / f"{name}.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def find_key(question, *, since=None, agent=None, no_chinese=False) -> str:
    return hashlib.sha256(json.dumps([question, since, agent, bool(no_chinese)], ensure_ascii=False).encode("utf-8")).hexdigest()[:24]


def reusable(key, *, now=None) -> dict | None:
    """The newest same-key run still searching, or answered within the hour (a failure is never reused). Called
    under the key's lock, which every start holds: a run without its finder's session there is a start that died."""
    now = time.time() if now is None else now
    best = None
    for path in (STATE / "runs").glob("find-*.json"):
        run = _load(path)
        if not run or run.get("key") != key:
            continue
        searching = (run.get("state") not in TERMINAL and run.get("sessionId")
                     and now - (run.get("startedAt") or 0) < 3 * 3600)
        fresh = run.get("state") == "ready" and now - (run.get("finishedAt") or 0) < REUSE_SECONDS
        if (searching or fresh) and (best is None or (run.get("startedAt") or 0) > (best.get("startedAt") or 0)):
            best = run
    return best


def sweep(*, now=None, force=False) -> int:
    """Remove receipts and run folders older than a week (at most every six hours); a run still searching stays."""
    import shutil
    now = time.time() if now is None else now
    stamp = STATE / ".sweep"
    try:
        if not force and now - stamp.stat().st_mtime < SWEEP_SECONDS:
            return 0
    except OSError:
        pass
    STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
    stamp.touch()
    removed = 0
    for path in (STATE / "runs").glob("find-*.json"):
        run = _load(path) or {}
        clock = run.get("finishedAt") or run.get("startedAt") or path.stat().st_mtime
        if now - clock < KEEP_SECONDS or (run.get("state") not in TERMINAL and now - clock < 2 * KEEP_SECONDS):
            continue
        with contextlib.suppress(OSError):
            path.unlink()
            removed += 1
        if run.get("scratch") and Path(run["scratch"]).name == run.get("runId"):
            shutil.rmtree(run["scratch"], ignore_errors=True)
    return removed


# ----------------------------------------------------------------------------- start, collect, render

async def build_index(wf, *, since=None, refresh=False, now=None) -> tuple[list[dict], list[str], dict]:
    """All sources in parallel: the Workflowy root titles and fork result pages beside the local History, card,
    seal, star and live reads. Program entries come from program_index, fork results from result_index (dated by
    History), merged newest first."""
    from oc_view_now import window_seconds
    import oc_seal_ledger
    from oc_pins import SessionPins
    from program_cards import ProgramCards
    now = time.time() if now is None else now

    def local():
        history, history_note = read_history()
        live, live_notes = live_programs()
        try:
            seals = oc_seal_ledger.read()
        except Exception:  # noqa: BLE001 — seals and stars refine the state only
            seals = {}
        try:
            pins = SessionPins().all()
        except Exception:  # noqa: BLE001
            pins = {}
        return history, history_note, ProgramCards().all(), live, live_notes, seals, pins

    (roots, roots_note), (pages, pages_note), (history, history_note, cards, live, live_notes, seals, pins) = \
        await asyncio.gather(read_roots(wf, refresh=refresh, now=now), read_results(wf, refresh=refresh, now=now),
                             asyncio.to_thread(local))
    since_ms = (now - window_seconds(since)) * 1000 if since else None
    programs = program_index(history, cards, live, roots, seals=seals, pins=pins, since_ms=since_ms,
                             roots_known=bool(roots))
    dates = await asyncio.to_thread(read_fork_dates, [p.get("fork") for p in pages.values()])
    entries = merged_index(programs, result_index(pages, dates, since_ms=since_ms))
    notes = [n for n in (history_note, roots_note, pages_note, *live_notes) if n]
    sources = {"history": len(history), "cards": len(cards), "live": len(live), "roots": len(roots),
               "results": len(pages)}
    return entries, notes, sources


# @beacon[
#   id=oc-view-find@start_find,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=One search: builds and writes the index (program_index's programs and result_index's fork result pages, merged) and the fixed prompt (find_prompt), captures the untagged 🔎 Boom find page as record_kind socket in the caller's Manager-Session Dock (result_parent) and starts the programless finder seat (launch_finder: quick-ds41go-flash by default, one start fallback, the no-Chinese rule), recording each step on the receipt; seat chatter goes to the run's log.,
# ]
async def start_find(run, *, refresh=False) -> dict:
    """Index, socket and seat for a new receipt; any failure is recorded on the receipt, never raised."""
    from oc_seal import SealClient
    from oc_view_run import result_parent
    scratch = Path(run["scratch"])
    scratch.mkdir(parents=True, exist_ok=True, mode=0o700)
    index_path, answer_path, log_path = scratch / "program-index.txt", scratch / "answer.txt", scratch / "finder.log"
    try:
        async with SealClient() as wf:
            entries, notes, sources = await build_index(wf, since=run.get("since"), refresh=refresh)
            text, recent = index_text(entries, notes=notes, since=run.get("since"))
            index_path.write_text(text, encoding="utf-8", newline="\n")
            _save(scratch / "program-index.json", {"entries": entries})
            dated = [e["last"] for e in entries if e.get("last")]
            results = sum(1 for e in entries if e.get("type") == "result")
            save_run(run, state="starting", indexPath=str(index_path), answerPath=str(answer_path), logPath=str(log_path),
                     index={"programs": len(entries) - results, "results": results, "recent": recent, "notes": notes,
                            "sources": sources, "from": min(dated) if dated else None, "to": max(dated) if dated else None})
            prompt = find_prompt(run["question"], index_path=index_path, answer_path=answer_path,
                                 programs=len(entries) - results, recent=recent, no_chinese=run.get("noChinese"),
                                 results=results)
            parent = await result_parent(wf, run)
            reply = await wf.call("anchor", "point.capture", {"parent_handle": parent,
                                  "name": "🔎 Boom find · " + crop(run["question"], 80), "content": prompt, "ap_id": "auto",
                                  "record_kind": "socket"})
            captured = json.loads(reply) if isinstance(reply, str) else reply
            socket = (captured.get("detail") or {}).get("ap_id") or captured.get("ap_id")
            if captured.get("success") is False or not _AP.fullmatch(str(socket or "")):
                raise RuntimeError(f"the finder's socket capture returned no AP-ID: {crop(json.dumps(captured), 200)}")
            save_run(run, socket=socket)
        sid, launch = await asyncio.to_thread(
            launch_finder, run["agent"], socket=socket, title="Boom find · " + crop(run["question"], 60),
            log_path=str(log_path), allocated=lambda sid: save_run(run, sessionId=sid),
            no_chinese=run.get("noChinese"))
        import oc_view_research as research
        return save_run(run, state="searching", sessionId=sid, investigator=research.investigator_of(launch))
    except (SystemExit, Exception) as error:  # noqa: BLE001
        return save_run(run, state="failed", finishedAt=time.time(), error=crop(error, 400))


def parse_answer(text) -> tuple[list[tuple[str, str]], str | None]:
    """`match [ap:CORE] · why` lines (best first, at most MATCHES_MAX, duplicates dropped) and a `none · …` note."""
    matches, none = [], None
    for line in str(text or "").splitlines():
        found = _MATCH.match(line)
        if found:
            core = found.group(1).upper()
            if core not in {c for c, _ in matches} and len(matches) < MATCHES_MAX:
                matches.append((core, found.group(2).strip()))
            continue
        empty = _NONE.match(line)
        if empty and none is None:
            none = empty.group(1).strip() or "nothing fits"
    return matches, none


def wait_seat(run, seconds) -> int:
    """0 the finder's turn ended · 2 still searching after `seconds` · anything else a failure exit (a wait that
    raises is exit 1, its words in the log)."""
    import oc_seat as seat
    import oc_view_research as research
    if seconds <= 0:
        return 2
    try:
        return research._quiet_call(run["logPath"], seat.wait_any, run["sessionId"], int(seconds))
    except (SystemExit, Exception) as error:  # noqa: BLE001
        with contextlib.suppress(OSError), open(run["logPath"], "a", encoding="utf-8") as log:
            log.write(f"\n❌ wait: {error}\n")
        return 1


def log_problem(path) -> str | None:
    """The finder log's last ❌ line (an API error the seat's turn ended on, say), for the failure message."""
    try:
        lines = Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
    except (OSError, TypeError):
        return None
    return next((crop(line, 240) for line in reversed(lines) if line.lstrip().startswith("❌")), None)


def collect(run) -> dict:
    """The finder's answer file → the receipt's matches, each carrying its index entry; a missing answer fails."""
    answer = Path(run["answerPath"])
    text = answer.read_text(encoding="utf-8", errors="replace") if answer.is_file() else ""
    matches, none = parse_answer(text)
    if not matches and none is None:
        why = ("an answer it did not phrase as match or none lines" if text.strip() else
               "an empty answer file" if answer.is_file() else "no answer file")
        problem = log_problem(run.get("logPath"))
        return save_run(run, state="failed", finishedAt=time.time(),
                        error=f"The finder ended with {why}" + (f" ({problem})" if problem else "")
                        + f"; its socket {run.get('socket')} and log {run.get('logPath')} say what happened.")
    entries = {e["core"]: e for e in (_load(Path(run["scratch"]) / "program-index.json") or {}).get("entries", [])}
    return save_run(run, state="ready", finishedAt=time.time(), none=None if matches else none,
                    matches=[{"core": core, "reason": reason, "entry": entries.get(core)} for core, reason in matches])


def _age(ms, now) -> str:
    seconds = max(0, now - ms / 1000)
    return f"{int(seconds // 3600)}h" if seconds < 172800 else f"{int(seconds // 86400)}d"


def match_lines(number, match, *, now=None) -> list[str]:
    """One match: a NOW-like row, why it matches, its Purpose (a fork result: its human account's first lines and
    its Programs lines), and the commands to look closer."""
    now = time.time() if now is None else now
    entry, handle = match.get("entry"), f"[ap:{match['core']}]"
    if not entry:
        return [f"{number}. ? {handle} (not in the index: the finder found it elsewhere)",
                f"   why: {crop(match.get('reason'), CROP['reason'])}",
                f"   look closer: oc.sh view \"{handle}\" -v"]
    facts = [entry.get("kind") or "kind UNKNOWN", f"MS-{entry['ms']}" if entry.get("ms") else None,
             span(entry) + (f" (last active {_age(entry['last'], now)} ago)" if entry.get("last") else ""),
             entry.get("state"), entry.get("where")]
    result = entry.get("type") == "result"
    glyph = ("🚜" if entry.get("kind", "").startswith("forklift") else "🍴") if result else GLYPH.get(entry.get("group"), "✓")
    lines = [f"{number}. {glyph} {handle} {crop(entry['title'], 110)} · " + " · ".join(f for f in facts if f),
             f"   why: {crop(match.get('reason'), CROP['reason'])}"]
    if result:
        if entry.get("human"):
            lines.append(f"   🗣️ For the human: {crop(entry['human'], 200)}")
        if entry.get("programs"):
            lines.append(f"   Programs: {crop('; '.join(entry['programs']), 200)}")
        looks = [f"oc.sh view \"{handle}\"", f"oc.sh human \"{handle}\""]
        if entry.get("fork"):
            looks.append(f"oc.sh ask {entry['fork']} (the fork still holds its context)")
        lines.append("   look closer: " + " · ".join(looks))
        return lines
    if entry.get("purpose"):
        lines.append(f"   📇 Purpose: {crop(entry['purpose'], 200)}")
    looks = [f"oc.sh view \"{handle}\" -v"]
    if entry.get("card"):
        looks.append(f"oc.sh card \"{handle}\" --show")
    looks.append(f"oc.sh ask \"{handle}\"" if not entry.get("trimmed") else "(no ask: its conversations were trimmed)")
    lines.append("   look closer: " + " · ".join(looks))
    return lines


def render_find(run, *, reused=False, now=None) -> list[str]:
    now = time.time() if now is None else now
    index, matches = run.get("index") or {}, run.get("matches") or []
    who = run.get("investigator") or {}
    finder = f"{who.get('model') or who.get('agent')}" + (f" ({who['agent']})" if who.get("agent") and who.get("model") else "")
    if who.get("fallback") and who.get("requested"):
        finder += f", after {who['requested']} refused to start"
    took = f"{int((run.get('finishedAt') or now) - (run.get('startedAt') or now))} s"
    count = (f"{len(matches)} possible matches" if len(matches) > 1 else "1 match" if matches else "no program clearly matches")
    scope = (f"{index.get('programs', '?')} programs" + (f" and {index['results']} fork results" if index.get("results") else "")
             + " indexed" + (f" ({day(index['from'])} → {day(index['to'])})" if index.get("from") else ""))
    lines = [f"FIND · “{crop(run['question'], 120)}” · {count} · {scope}" + (f" · --since {run['since']}" if run.get("since") else "")
             + f" · {finder} · {took}" + (f" · answered {datetime.fromtimestamp(run['finishedAt'], EASTERN).strftime('%H:%M')}, reused (--refresh searches again)" if reused else "")]
    lines += [f"note: {n}" for n in index.get("notes") or []]
    for number, match in enumerate(matches, 1):
        lines += match_lines(number, match, now=now)
    if not matches:
        lines.append(f"   searched: {crop(run.get('none'), 400)}")
        lines.append("   Try other words, a date or part of its title, or a frontier finder: --find-agent quick-opus55-high.")
    lines.append(f"Finder's socket: {run.get('socket')} · its index: {run.get('indexPath')}")
    return lines


def wait_on_line(run, seconds, manager: dict | None = None) -> str:
    from oc_view_now import rewait_line
    launcher = str(Path(__file__).resolve().with_name("oc.sh"))
    return rewait_line("Still searching", f"bash {launcher} view --wait-on {run['runId']}", seconds, manager,
                       default=WAIT_DEFAULT)


def finish(run, wait, *, reused=False) -> int:
    """Wait and collect: raw 0 answered / 2 searching / 1 failed; a proven Manager's pending notification is clean.
    Its foreground wait still stops at MANAGER_FOREGROUND_S and prints the exact background re-arm."""
    if run.get("state") not in TERMINAL and not run.get("sessionId"):
        run = save_run(run, state="failed", finishedAt=time.time(), error="The search stopped before its finder started.")
    if run.get("state") not in TERMINAL:
        from oc_view_now import MANAGER_FOREGROUND_S, manager_call
        manager = manager_call(wait)
        if manager and manager["foreground"]:
            wait = MANAGER_FOREGROUND_S
        code = wait_seat(run, wait)
        if code == 2:
            print(wait_on_line(run, wait, manager))
            from oc_doorbell import normal_code
            return normal_code(2, manager is not None)
        run = collect(run) if code == 0 else save_run(
            run, state="failed", finishedAt=time.time(),
            error=f"The finder could not be collected (seat wait exit {code}); its socket {run.get('socket')} and log {run.get('logPath')}.")
    if run.get("state") == "failed":
        print(f"FIND · “{crop(run['question'], 120)}” · failed: {run.get('error')}")
        print("   Search again with --refresh (and --find-agent quick-ds41-flash if OpenCode Go is at capacity).")
        return 1
    print("\n".join(render_find(run, reused=reused)))
    return 0


# @beacon[
#   id=oc-view-find@run_find,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=Find reuses joins or starts one keyed search and prints matches or its exact wait-on re-arm; a proven Manager's pending notification ends cleanly while other callers retain exit 2 and real search errors stay non-zero. Finder choice no-Chinese scope and foreground wait cap remain unchanged.,
# ]
def run_find(args) -> int:
    """`oc.sh view --find QUESTION` (or `--wait-on find-…`): reuse, join or start one search, then wait and print."""
    import oc_view_research as research
    wait = WAIT_DEFAULT if args.wait is None else args.wait
    with contextlib.suppress(OSError):
        sweep()
    if getattr(args, "wait_on", None):
        runs = [load_run(run_id) for run_id in args.wait_on]
        missing = [run_id for run_id, run in zip(args.wait_on, runs) if not run]
        if missing:
            print(f"view: --wait-on {missing[0]}: no such program search")
            return 2
        return max(finish(run, wait) for run in runs)
    no_chinese = research.no_chinese_requested(args.no_chinese)
    agent = find_agent_choice(args.find_agent, no_chinese=no_chinese)
    key = find_key(args.find, since=args.since, agent=agent, no_chinese=no_chinese)
    with _locked("key-" + key):
        run = None if args.refresh else reusable(key)
        reused = bool(run and run.get("state") == "ready")
        if run is None:
            from oc_doorbell import nearest_runtime
            run_id = "find-" + uuid.uuid4().hex[:12]
            runtime = nearest_runtime(os.environ)
            run = save_run({"schema_version": 1, "runId": run_id, "key": key, "question": args.find,
                            "since": args.since, "agent": agent, "noChinese": no_chinese, "state": "indexing",
                            "startedAt": time.time(), "finishedAt": None, "scratch": str(SCRATCH / run_id),
                            "callerRuntime": runtime,
                            "callerSession": os.environ.get("CC_CONTEXT_EXECUTION_ID" if runtime == "claude" else "OPENCODE_SESSION_ID")})
            run = asyncio.run(start_find(run, refresh=args.refresh))
    return finish(run, wait, reused=reused)
