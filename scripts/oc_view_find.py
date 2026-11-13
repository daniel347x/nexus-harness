"""The boom's program search: `oc.sh view --find QUESTION` names zero, one or a few programs.

Dan describes a program he ran ("a couple of weeks ago, the one about …"); the answer is the programs he may mean,
each as a NOW-like row with the commands to look closer. Programs only, full and quick: a Manager-direct quick
seat, fork, forklift or helper has no program and is never indexed.

The index (program_index), local and deterministic, one line per program, newest activity first:
  * History's units (the oc_history archive, read-only): every program since the archive began, its trimmed ones
    included: first and last activity, conversations and how many were trimmed, its Conductor's title and Manager
    session. A program whose live sessions were trimmed is found here.
  * the local 📇 card store (ProgramCards): title, quick or full, Purpose, Result, Owed.
  * the last seven days of live sessions (oc_view_now.window_inventory and program_rows): running and needs-you,
    and the programs History has not archived yet.
  * Workflowy's program roots: every `#prog-root` under the Manager Sessions Dock, live and archived (one render
    with include_archives, kept six hours; --refresh renews it): the root title, quick or full, 📦 archived or live,
    its Manager session.
  * the seal ledger and the program stars, for the same four-group rule the NOW list uses (program_cards.group).

The search (start_find) writes the index and the fixed prompt (find_prompt), captures one socket
(`🔎 Boom find · …`, untagged) in the caller's Manager-Session Dock and starts one programless quick seat, the
finder: default quick-ds41go-flash (DeepSeek on OpenCode Go), --find-agent AGENT or OC_VIEW_FIND_AGENT; a start
refusal falls back once to quick-ds41-flash (the same model on OpenRouter); under the no-Chinese rule the finder is
quick-haiku55-high, falling back to quick-sol61-medium. The finder answers from the index when it can and digs
(sift, search, cards; archives included) only when it cannot, writing `match [ap:CORE] · why` lines to its answer
file. run_find waits for it (--wait, default 540 s, a Manager's own foreground wait 30 s; past it, exit 2 with one
--wait-on line, a Manager's to be run in the background), renders each match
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
ROOTS_SECONDS = 6 * 3600          # Workflowy root titles reused this long; --refresh renews them
REUSE_SECONDS = 3600              # the same question within the hour shows the stored answer
KEEP_SECONDS = 7 * 86400          # receipts and run files swept after a week
SWEEP_SECONDS = 6 * 3600
LIVE_DAYS = 7                     # live sessions scanned for running and needs-you programs
RECENT_DAYS = 7                   # the index head the finder reads whole ("more likely in the last week")
MATCHES_MAX = 5
WAIT_DEFAULT = 540
CROP = {"title": 160, "purpose": 240, "result": 160, "owed": 100, "reason": 300}
EASTERN = ZoneInfo("America/New_York")
TERMINAL = ("ready", "failed")
GLYPH = {"running": "▶", "needs_you": "⏸", "finished": "✓"}
_AP = re.compile(r"\[ap:([A-Za-z0-9]{6})\]")
_CONDUCTOR_PREFIX = re.compile(r"^\[ap:[A-Za-z0-9]+\]-\d+\s*[·:\-–—]\s*")
_HEADING = re.compile(r"^(#+) \[[0-9a-f]+\] (.*)$")
_METRICS = re.compile(r"\s+▸\S* · desc:.*$")
_MATCH = re.compile(r"^\W*match\s+\[ap:([A-Za-z0-9]{6})\]\s*[·:\-–—]?\s*(.*)$", re.I)
_NONE = re.compile(r"^\W*none\b\s*[·:\-–—]?\s*(.*)$", re.I)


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
    """core → {title, kind, archived, ms} for every `#prog-root` heading of a headings-only lens render, its
    Manager session from the nearest `Manager-Session-NNN` ancestor heading. The renderer marks archived nodes 📦."""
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
        kind = "quick" if re.search(r"QUICK\s+PROGRAM", rest) else "full" if re.search(r"\bPROGRAM\b", rest) else None
        out[ap.group(1).upper()] = {"title": program_title(rest), "kind": kind, "archived": archived,
                                    "ms": manager_session(ms)}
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


def live_programs(days=LIVE_DAYS) -> tuple[dict, list]:
    """core → the NOW classification of every program with a session in the last `days`, on both backends."""
    from oc_view_now import program_rows, window_inventory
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
                             "title": row.title}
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
#   comment=The find index: one entry per program (never a quick seat outside a program) merged from History's units (trimmed programs included), the 📇 cards, the NOW classification of the last week's live sessions and Workflowy's live and archived #prog-root titles; seals and program stars give program_cards.group's verdict and reason; newest activity first, undated roots last; --since keeps the window. The compact NOW list names and adds its trimmed programs from it (oc_view_now.history_rows).,
# ]
def program_index(history, cards, live, roots, *, seals=None, pins=None, since_ms=None, roots_known=None) -> list[dict]:
    """Merge the sources into index entries, newest activity first (undated Workflowy-only roots last)."""
    from program_cards import group
    import oc_seal_ledger
    seals, pins = seals or {}, pins or {}
    roots_known = bool(roots) if roots_known is None else roots_known
    entries = []
    for core in set(history) | set(cards) | set(live) | set(roots):
        h, c, l, w = history.get(core), cards.get(core), live.get(core), roots.get(core)
        card = c or {}
        purpose_at = ((card.get("purpose") or {}).get("at") or 0) * 1000 or None
        first = min((x for x in ((h or {}).get("first"), (l or {}).get("first"), purpose_at) if x), default=None)
        last = max((x for x in ((h or {}).get("last"), (l or {}).get("updated"), purpose_at,
                                ((card.get("result") or {}).get("at") or 0) * 1000) if x), default=None)
        if since_ms and (not last or last < since_ms):
            continue
        seal = seals.get(core)
        sealed = oc_seal_ledger.outcome(seal) if seal else ("completed" if (h or {}).get("sealedAt") else None)
        sealed_at = (seal or {}).get("sealed_at") or (h or {}).get("sealedAt")
        mark = (pins.get("program:" + core) or {}).get("mark")
        if l:
            display, verdict = l["group"], (("needs_you", l.get("reason") or "") if l["group"] == "needs_you" else None)
        else:
            verdict = group(c, live=False, quiet_since=(last / 1000) if last else None, sealed=sealed, mark=mark)
            display = "needs_you" if verdict[0] == "needs_you" and not verdict[1].startswith("owed") else "finished"
        owed = list(((card.get("owed") or {}).get("items")) or [])
        entries.append({
            "core": core, "handle": f"[ap:{core}]",
            "title": (w or {}).get("title") or card.get("title") or (l or {}).get("title") or (h or {}).get("title") or "(untitled)",
            "kind": card.get("kind") or (w or {}).get("kind"),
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
    first, last = day(entry.get("first")), day(entry.get("last"))
    if not last:
        return "dates unknown"
    if not first or first == last:
        return last
    return f"{first} → {last[5:] if first[:4] == last[:4] else last}"


def index_line(entry) -> str:
    """One grep-friendly line: handle · kind · MS · dates · state · where · title ‖ Purpose ‖ Result ‖ Owed."""
    head = [entry["handle"], entry.get("kind"), f"MS-{entry['ms']}" if entry.get("ms") else "MS-?",
            span(entry), entry.get("state"), entry.get("where"), crop(entry["title"], CROP["title"])]
    line = " · ".join(part for part in head if part)
    if entry.get("purpose"):
        line += " ‖ Purpose: " + crop(entry["purpose"], CROP["purpose"])
    if entry.get("result"):
        line += " ‖ Result: " + crop(entry["result"], CROP["result"])
    if entry.get("owed"):
        line += " ‖ Owed: " + crop(entry["owed"][0], CROP["owed"]) + (f" (+{len(entry['owed']) - 1})" if len(entry["owed"]) > 1 else "")
    return line


def recent_phrase(recent) -> str:
    """Where the last RECENT_DAYS days sit in the index file (its programs start on line 4)."""
    if not recent:
        return f"No program was active in the last {RECENT_DAYS} days."
    return f"Lines 4 to {recent + 3} are the {recent} programs active in the last {RECENT_DAYS} days."


def index_text(entries, *, notes=(), since=None, now=None) -> tuple[str, int]:
    """The index file: three header lines, then one line per program. Returns (text, programs in the last 14 days)."""
    now = time.time() if now is None else now
    recent = sum(1 for e in entries if e.get("last") and e["last"] >= (now - RECENT_DAYS * 86400) * 1000)
    dated = [e["last"] for e in entries if e.get("last")]
    header = [
        f"# Program index · {len(entries)} programs" + (f" active in the last {since}" if since else "")
        + (f" · {day(min(dated))} → {day(max(dated))}" if dated else "") + " · newest activity first · built "
        + datetime.fromtimestamp(now, EASTERN).strftime("%Y-%m-%d %H:%M") + " EST",
        "# One line per program: handle · quick|full · Manager session · first → last activity · state · its conversations "
        "and Workflowy root · title ‖ Purpose ‖ Result ‖ Owed (its 📇 card, cropped; programs before 2026-10-28 have no card).",
        "# " + recent_phrase(recent) + "".join(f" Note: {note}." for note in notes),
    ]
    return "\n".join(header + [index_line(e) for e in entries]) + "\n", recent


# ----------------------------------------------------------------------------- the finder: prompt, agent, launch

def find_prompt(question, *, index_path, answer_path, programs, recent, no_chinese=False) -> str:
    """The finder's fixed brief: the same words every time but for the paths, the counts and Dan's question."""
    launcher = str(Path(__file__).resolve().with_name("oc.sh"))
    return "\n\n".join([
        "You are a QUICK WORKER finding programs for Dan: the boom's program search (`oc.sh view --find`). "
        "You read and search; you never change anything.",
        "Dan's question, verbatim (JSON): " + json.dumps(question, ensure_ascii=False),
        "Find the programs Dan means: zero, one or a few. Programs only, full and quick, each with its own [ap:CORE] "
        "root; never a quick worker, fork, helper or Manager job.",
        f"1. The index: {index_path}. {programs} programs, one line each, newest activity first: handle · quick|full · "
        "Manager session · first → last activity · state · its conversations and Workflowy root · title ‖ Purpose ‖ "
        "Result ‖ Owed (from its 📇 card, cropped; programs before 2026-10-28 have no card). " + recent_phrase(recent)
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
        f"   - one program: node read \"[ap:CORE]\" (an archived root is answered from its archive), or `bash {launcher} "
        "card \"[ap:CORE]\" --show`.\n"
        "   Last resort, only for words said inside a conversation that none of these found, and at most once: "
        f"`bash {launcher} search --grep \"TEXT\" --since 30d --max-hits 40`, in the foreground (it reads every "
        "conversation, live and in History, and can take minutes); session titles start with their program's [ap:CORE].",
        f"3. Answer in the file {answer_path} (UTF-8), one line per match, best first, at most {MATCHES_MAX}:\n"
        "   match [ap:CORE] · why it matches, in one plain sentence Dan can check\n"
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
    """All sources in parallel: the Workflowy root titles beside the local History, card, seal, star and live reads."""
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

    (roots, roots_note), (history, history_note, cards, live, live_notes, seals, pins) = await asyncio.gather(
        read_roots(wf, refresh=refresh, now=now), asyncio.to_thread(local))
    since_ms = (now - window_seconds(since)) * 1000 if since else None
    entries = program_index(history, cards, live, roots, seals=seals, pins=pins, since_ms=since_ms,
                            roots_known=bool(roots))
    notes = [n for n in (history_note, roots_note, *live_notes) if n]
    sources = {"history": len(history), "cards": len(cards), "live": len(live), "roots": len(roots)}
    return entries, notes, sources


# @beacon[
#   id=oc-view-find@start_find,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=One search: builds and writes the index (program_index) and the fixed prompt (find_prompt), captures the untagged 🔎 Boom find socket in the caller's Manager-Session Dock (result_parent) and starts the programless finder seat (launch_finder: quick-ds41go-flash by default, one start fallback, the no-Chinese rule), recording each step on the receipt; seat chatter goes to the run's log.,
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
            save_run(run, state="starting", indexPath=str(index_path), answerPath=str(answer_path), logPath=str(log_path),
                     index={"programs": len(entries), "recent": recent, "notes": notes, "sources": sources,
                            "from": min(dated) if dated else None, "to": max(dated) if dated else None})
            prompt = find_prompt(run["question"], index_path=index_path, answer_path=answer_path,
                                 programs=len(entries), recent=recent, no_chinese=run.get("noChinese"))
            parent = await result_parent(wf, run)
            reply = await wf.call("anchor", "point.capture", {"parent_handle": parent,
                                  "name": "🔎 Boom find · " + crop(run["question"], 80), "content": prompt, "ap_id": "auto"})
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
    """One match: a NOW-like row, why it matches, its Purpose, and the commands to look closer."""
    now = time.time() if now is None else now
    entry, handle = match.get("entry"), f"[ap:{match['core']}]"
    if not entry:
        return [f"{number}. ? {handle} (not in the index: the finder found it elsewhere)",
                f"   why: {crop(match.get('reason'), CROP['reason'])}",
                f"   look closer: oc.sh view \"{handle}\" -v"]
    facts = [entry.get("kind") or None, f"MS-{entry['ms']}" if entry.get("ms") else None,
             span(entry) + (f" (last active {_age(entry['last'], now)} ago)" if entry.get("last") else ""),
             entry.get("state"), entry.get("where")]
    lines = [f"{number}. {GLYPH.get(entry.get('group'), '✓')} {handle} {crop(entry['title'], 110)} · "
             + " · ".join(f for f in facts if f),
             f"   why: {crop(match.get('reason'), CROP['reason'])}"]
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
    scope = f"{index.get('programs', '?')} programs indexed" + (f" ({day(index['from'])} → {day(index['to'])})" if index.get("from") else "")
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
    """Wait for a searching run, collect and print it; exit 0 answered, 2 still searching, 1 failed. A Manager's own
    foreground wait stops at oc_view_now.MANAGER_FOREGROUND_S, and its line says to wait again in the background."""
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
            return 2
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
#   comment=The --find entry point: one normalized question, the finder choice (--find-agent, OC_VIEW_FIND_AGENT, quick-ds41go-flash; the no-Chinese rule) and --since make one key; the same key answered within the hour is shown again and one still searching is joined, else start_find runs; waits --wait seconds (default 540; a Manager's own foreground wait stops at 30 s) and prints zero, one or a few NOW-like matches with the commands to look closer; --wait-on find-… resumes a wait; exit 2 prints one --wait-on line (a Manager's: wait again in the background).,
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
