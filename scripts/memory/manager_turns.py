"""Dan's conversation with the Manager as a person reads it: his words and the Manager's replies, no tool calls.

One read-only reader for every caller that needs the Manager's conversations as text: the Desk's first message
(``desk_feed``), ``oc.sh desk conversation``, and any later index of the Manager's own words.

conversations() -> ([Conversation], info): every Manager conversation, newest activity first. History's archive
    (role manager; the memory's own seats excluded, as level 1 excludes them) and every live Manager source: a
    Claude transcript newer than History's copy (or not in History yet) through History's own reducer, and a Neon
    (Antigravity) Manager execution through the same ``oc_history.Sources`` read-only interface (one shared reader:
    AntigravityLive). Each live source fails on its own, recorded under info["claude"] / info["agy"].
entries(conversation, turns) -> [Entry]: text only. Dan's turns by level 1's classifier (his own or relayed words,
    reply wrappers unwrapped); the Manager's text replies (consecutive replies joined), never a tool call; every other
    user-role message (an inbox batch, a program's or the Desk's message, a task notification) as a marker naming
    its sender, never its text.
recent(...), about(...): the two selections (the newest stretch; the turns naming a program's handle).
select(...) -> one structured selection; render(selection) -> its Markdown; as_json(selection) -> plain rows;
desk_feed(...) -> select and render, never raising: the Desk's default run input.

Nothing here is evidence: a quotation the Desk cites still goes through ``oc.sh mem`` and the quotation check.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
import json
import re
import sqlite3
import time
from pathlib import Path
from typing import Callable
from zoneinfo import ZoneInfo
import zlib

from memory import l1_history

NY = ZoneInfo("America/New_York")
# Defaults; config/memory.json's overlay may set any of them under "desk_feed".
DEFAULTS = {"recent_chars": 60000, "recent_sessions": 2, "per_turn": 4000,
            "program_chars": 12000, "program_sessions": 8, "programs_chars": 48000}
NEW_SESSION_HOURS = 2   # a Manager transcript newer than this and unknown to History is checked with the host
ANTIGRAVITY = "antigravity:"   # oc_pins.py's permanent live key: antigravity:agy-‹host UUID›


@dataclass
class Conversation:
    key: str                  # History's key: claude:cc-…, opencode:ses_… or antigravity:agy-…
    id: str                   # cc-…, ses_… or agy-…
    name: str                 # Manager-Session-NNN when known, else the id
    last_at: int              # newest activity, epoch ms
    source: str = "history"   # history | live
    path: str | None = None   # the live Claude transcript, when source is live
    archived_at: int = 0
    backend: str = "claude"   # claude | opencode | antigravity
    record: dict | None = None   # an Antigravity live execution record, reduced through oc_history.Sources


@dataclass
class Entry:
    session: str              # the conversation's name
    sid: str                  # its id
    seq: int                  # the turn's position in the conversation
    ts: int                   # epoch ms
    who: str                  # dan | manager | other
    text: str = ""
    label: str = ""           # dan: "relayed" when relayed; other: whose message it was
    ref: str | None = None    # dan: level 1's document key for the turn (h:‹History key›#‹turn id›)
    count: int = 1            # other: how many consecutive messages this marker stands for
    until: int = 0            # other: the last one's time
    senders: dict = field(default_factory=dict)


def _ms(path: Path) -> int:
    return int(path.stat().st_mtime * 1000)


def _cwd(row: dict) -> str | None:
    source = row.get("source_json") or {}
    source = json.loads(source) if isinstance(source, str) else source
    return row.get("cwd") or source.get("cwd")


def _folder(root: Path, cwd: str) -> Path:
    # Claude names a project folder by replacing every non-alphanumeric character of its path.
    return root / re.sub(r"[^A-Za-z0-9]", "-", cwd)


# @beacon[
#   id=opc-memory@antigravity_live,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=The live Neon Manager source shared by the Desk feed and memory: discover typed Managers through Room.sessions and reduce their on-disk native prefixes through History's shared adapter and read-only automated Send attribution; no host select or events reader remains.,
# ]
class AntigravityLive:
    """Room-discovered Neon Manager conversations through History's pure native reducer.

    ``sources`` is an ``oc_history.Sources`` (or a fixture with its three Antigravity methods: ``antigravity_list``,
    ``antigravity_session`` and ``antigravity_reduce``); None builds the default one lazily, so importing this module
    never needs History. Conversations keep the session row's exact ``key``/``id``, so a live turn's ref is the same
    ref History later archives, and each turn's own clock is preserved by the shared reducer.
    """

    def __init__(self, sources=None, *, room=None):
        self._sources = sources
        self._room = room

    @property
    def sources(self):
        if self._sources is None:
            from oc_history import Sources
            self._sources = Sources()
        return self._sources

    def conversations(self) -> list[Conversation]:
        """Typed Room Managers only; a Desk, proxy or claim writer never enters Dan's feed."""
        from engine.room import Room
        sources = self.sources
        build = getattr(sources, "antigravity_session", None)
        if build is None:
            from oc_history import antigravity_session as build
        found, cursor = [], None
        room = self._room or Room.open()
        try:
            while True:
                page = room.sessions(backend="antigravity", kind="manager", limit=200, cursor=cursor)
                if page.get("error"):
                    raise ValueError("Room Manager inventory is unavailable: " + str(page["error"]))
                for item in page.get("items") or ():
                    record = {**item, "execution_id": item["id"], "host_uuid": item["id"][4:],
                              "first_launched_at": item.get("created")}
                    row = build(record)
                    key, sid = str(row.get("key") or ""), str(row.get("id") or "")
                    if not key or not sid or str(row.get("role", "")).lower() != "manager":
                        continue
                    if l1_history.excluded_source(row):
                        continue
                    found.append(Conversation(key=key, id=sid,
                                              name=row.get("chosen_name") or row.get("title") or sid,
                                              last_at=int(row.get("last_at") or row.get("created_at") or 0),
                                              source="live", backend="antigravity", record=record))
                if not page.get("more"):
                    break
                following = page.get("cursor")
                if not following or following == cursor:
                    raise ValueError("Room Manager inventory did not advance")
                cursor = following
        finally:
            if self._room is None:
                room.store.close()
        return found

    def turns(self, conversation: Conversation) -> list[dict]:
        """Read shared native-file turns with the same synthetic attribution as History."""
        return list(self.sources.antigravity_reduce(conversation.record).turns)


def antigravity_live(agy=None):
    """The live Antigravity source: the one shared reader, or an injected fixture with conversations()/turns()."""
    return AntigravityLive() if agy is None or agy is True else agy


# @beacon[
#   id=opc-memory@manager_conversations,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Lists Manager conversations with memory seats excluded; feeds prefer newer live Claude transcripts through History's reducer and live Neon Manager executions through the shared AntigravityLive source, each live read failing on its own, while archive-only incremental ingest selects the same conversations without a second reader.,
# ]
def conversations(*, now_ms: int | None = None, archive_path=None, rows: list[dict] | None = None, host=None,
                  projects=None, live: bool = True, after: int = 0, agy=None) -> tuple[list[Conversation], dict]:
    """→ (conversations newest first, {"live": "on"|"off", "reason"?, "agy"?, "claude"?}). Read-only; the seams are
    for tests. ``agy`` is the live Neon source (None: the shared oc_history reader; False: not read; an object:
    conversations()/turns())."""
    now_ms = now_ms or int(time.time() * 1000)
    rows = l1_history.history_rows(bodies=False, archive_path=archive_path, after=after) if rows is None else rows
    found: dict[str, Conversation] = {}
    folders = set()
    for row in rows:
        key = str(row.get("key") or "")
        backend = str(row.get("backend") or ("antigravity" if key.startswith(ANTIGRAVITY) else "claude"))
        found[row["id"]] = Conversation(
            key=key, id=row["id"], name=row.get("chosen_name") or row.get("title") or row["id"],
            last_at=int(row.get("last_at") or row.get("archived_at") or 0),
            archived_at=int(row.get("archived_at") or 0), backend=backend)
        if str(row["id"]).startswith("cc-") and _cwd(row):
            folders.add(_cwd(row))
    if not live:
        return sorted(found.values(), key=lambda c: (c.last_at, c.id), reverse=True), {
            "live": "off", "reason": "archive-only read"}
    claude_error = None
    try:
        if projects is None:
            from oc_claude_view import PROJECTS as projects
        root = Path(projects)
        for cwd in folders:
            folder = _folder(root, cwd)
            if not folder.is_dir():
                continue
            for path in folder.glob("*.jsonl"):
                eid, mtime = "cc-" + path.stem, _ms(path)
                known = found.get(eid)
                if known is not None:
                    if mtime > known.archived_at:   # History's copy is behind the transcript
                        known.source, known.path, known.last_at = "live", str(path), max(known.last_at, mtime)
                    continue
                if mtime < now_ms - NEW_SESSION_HOURS * 3600000:
                    continue   # an older transcript History never filed as a Manager is not one
                if host is None:
                    from oc_backend import connect
                    host = connect(require_seats=False, wait=False)
                record = host.call("state", execution_id=eid, wait=False) or {}
                if str(record.get("role", "")).lower() != "manager" or l1_history.excluded_source(
                        {"source_json": record}):
                    continue
                found[eid] = Conversation(key="claude:" + eid, id=eid,
                                          name=record.get("chosen_name") or record.get("title") or eid,
                                          last_at=mtime, source="live", path=str(path))
    except Exception as error:   # the live read is best effort: History's copy (15 minutes behind at most) remains
        claude_error = f"{type(error).__name__}: {str(error)[:160]}"
    neon = None
    if agy is not False:
        try:
            live = antigravity_live(agy).conversations()   # one complete read before any merge
            for conv in live:
                known = found.get(conv.id)
                if known is not None:
                    if conv.last_at > known.last_at:   # History's copy is behind the live Neon session
                        known.source, known.record, known.last_at = "live", conv.record, conv.last_at
                    known.backend = conv.backend
                    continue
                found[conv.id] = conv
            neon = {"live": "on"}
        except Exception as error:   # one live source's failure never hides another's
            neon = {"live": "off", "reason": f"{type(error).__name__}: {str(error)[:160]}"}
        if claude_error is None or neon["live"] == "on":
            info = {"live": "on"}
        else:
            info = {"live": "off", "reason": claude_error}
        info["agy"] = neon
        if claude_error is not None and neon["live"] == "on":
            info["claude"] = {"live": "off", "reason": claude_error}
    elif claude_error is not None:
        info = {"live": "off", "reason": claude_error}
    else:
        info = {"live": "on"}
    return sorted(found.values(), key=lambda c: (c.last_at, c.id), reverse=True), info


def history_turns(key: str, *, archive_path=None) -> list[dict]:
    """One archived conversation's reduced turns from History's bodies table (read-only)."""
    if archive_path is None:
        from oc_history_settings import load
        archive_path = load().archive_path
    db = sqlite3.connect(f"file:{Path(archive_path).expanduser()}?mode=ro", uri=True, timeout=2)
    try:
        row = db.execute("SELECT codec, body FROM bodies WHERE key=?", (key,)).fetchone()
    finally:
        db.close()
    if row is None:
        return []
    codec, body = row
    return json.loads(zlib.decompress(body) if "zlib" in (codec or "zlib") else body)


def turns(conversation: Conversation, *, archive_path=None, reducer: Callable | None = None,
          agy=None) -> list[dict]:
    """The conversation's turns: a live Neon execution through the shared source, its live Claude transcript when
    that is newer than History's copy, else History's body."""
    if conversation.source == "live":
        if conversation.backend == "antigravity":
            return antigravity_live(agy).turns(conversation)
        if conversation.path:
            if reducer is None:
                from oc_history import reduce_claude as reducer
            return reducer(conversation.path).turns
    return history_turns(conversation.key, archive_path=archive_path)


OTHER = {"origin:task-notification": "task notification", "origin:synthetic": "notice", "origin:relay": "relay",
         "origin:interrupt": "interrupt", "head:opener": "the opening prompt", "head:batch": "inbox batch",
         "head:desk": "the Desk", "head:notice": "notice", "head:halt": "a program's halt", "tail:from": "a forwarded "
         "message", "head:headsup": "a sub-session note", "head:recovery": "a recovery continue"}


def sender_of(verdict: l1_history.Verdict | str) -> str:
    """A dropped user message's sender, read from ``Verdict.sender`` (or ``OTHER`` map on non-label reasons)."""
    if isinstance(verdict, l1_history.Verdict):
        if verdict.sender:
            return verdict.sender
        reason = verdict.reason
    else:
        reason = str(verdict)
    return OTHER.get(reason) or reason.split(":", 1)[-1]


# @beacon[
#   id=opc-memory@manager_entries,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Projects reduced conversations as text only; feeds join consecutive Manager replies and native-message ingest keeps their own refs while retaining prose from turns that also made tool calls.,
# ]
def entries(conversation: Conversation, reduced: list[dict], *, join_assistant: bool = True) -> list[Entry]:
    """One prose projection; native-message ingest disables only the feed's consecutive-reply joining."""
    out: list[Entry] = []
    for turn in reduced:
        seq, ts = int(turn.get("seq") or 0), int(turn.get("ts") or 0)
        if turn.get("role") == "assistant":
            text = str(turn.get("text") or "").strip()
            if not text:
                continue   # a turn of tool calls only
            if join_assistant and out and out[-1].who == "manager":
                out[-1].text += "\n\n" + text
                continue
            ident = turn.get("id") or f"s{seq}"
            out.append(Entry(conversation.name, conversation.id, seq, ts, "manager", text,
                             ref=f"h:{conversation.key}#{ident}"))
        elif turn.get("role") == "user":
            verdict = l1_history.classify_turn(turn)
            if verdict.kind in ("dan", "relayed"):
                ident = turn.get("id") or f"s{seq}"
                out.append(Entry(conversation.name, conversation.id, seq, ts, "dan", verdict.text.strip(),
                                 label="relayed" if verdict.kind == "relayed" else "",
                                 ref=f"h:{conversation.key}#{ident}"))
            elif verdict.reason != "empty":
                sender = sender_of(verdict)
                if out and out[-1].who == "other":
                    marker = out[-1]
                    marker.count += 1
                    marker.until = ts
                    marker.senders[sender] = marker.senders.get(sender, 0) + 1
                else:
                    out.append(Entry(conversation.name, conversation.id, seq, ts, "other", label=sender,
                                     until=ts, senders={sender: 1}))
    return out


def clip(text: str, limit: int) -> str:
    """At most `limit` characters of one turn: its head and its tail, the cut counted. 0 keeps it whole."""
    if not limit or len(text) <= limit:
        return text
    head = limit * 3 // 4
    tail = limit - head
    return (text[:head].rstrip() + f"\n[… {len(text) - head - tail:,} characters not shown …]\n"
            + text[-tail:].lstrip())


def quoted(text: str) -> str:
    """A turn's text as a Markdown blockquote, so its own headings never read as the feed's sections."""
    return "\n".join("> " + line if line.strip() else ">" for line in text.splitlines())


def _clock(ts: int) -> str:
    return datetime.fromtimestamp(ts / 1000, NY).strftime("%H:%M %Z") if ts else "time unknown"


def block(entry: Entry, per_turn: int) -> str:
    """One entry as Markdown, exactly as it is counted against a budget."""
    if entry.who == "other":
        senders = ", ".join(f"{name} ×{n}" if n > 1 else name for name, n in entry.senders.items())
        first, last = _clock(entry.ts), _clock(entry.until)
        span = first if entry.count == 1 or first == last else f"{first}–{last}"
        noun = "message" if entry.count == 1 else "messages"
        return f"· {span} · {entry.count} {noun} not shown: {senders}"
    if entry.who == "dan":
        head = f"**Dan{' (relayed)' if entry.label == 'relayed' else ''}** · {_clock(entry.ts)}"
        if entry.ref:
            head += f" · turn {entry.ref.split('#', 1)[1][:8]}"
        return head + "\n" + quoted(clip(entry.text, per_turn))
    return f"**Manager** · {_clock(entry.ts)}\n" + quoted(clip(entry.text, per_turn))


class Reader:
    """Read each conversation's entries once per selection (one reader per feed)."""

    def __init__(self, archive_path=None, reducer=None, read=None, agy=None):
        self.archive_path, self.reducer, self.read, self.agy, self.cache = archive_path, reducer, read, agy, {}

    def __call__(self, conversation: Conversation) -> list[Entry]:
        if conversation.id not in self.cache:
            reduced = (self.read(conversation) if self.read else
                       turns(conversation, archive_path=self.archive_path, reducer=self.reducer, agy=self.agy))
            self.cache[conversation.id] = entries(conversation, reduced)
        return self.cache[conversation.id]


def recent(convs: list[Conversation], read: Callable, *, chars: int, sessions: int,
           per_turn: int) -> list[tuple[Conversation, list[Entry], bool]]:
    """The newest stretch: walk back from the newest turn across at most `sessions` conversations until `chars` is
    spent, never skipping a turn to fit a smaller one. → [(conversation, entries, whole?)], oldest first."""
    picked, used = [], 0
    for conv in convs[:max(0, sessions)]:
        found, taken, full = read(conv), [], False
        for entry in reversed(found):
            size = len(block(entry, per_turn)) + 2
            if used + size > chars and used:   # the newest turn is always shown, whatever its size
                full = True
                break
            taken.append(entry)
            used += size
        if taken:
            picked.append((conv, list(reversed(taken)), len(taken) == len(found)))
        if full:
            break
    return list(reversed(picked))


def about(convs: list[Conversation], read: Callable, core: str, *, chars: int, sessions: int, per_turn: int,
          skip: set | None = None) -> tuple[list[tuple[Conversation, list[Entry]]], int]:
    """Turns that name a program's AP-ID core (in Dan's or the Manager's text, or a marker's sender), each with its
    neighbouring turn on either side, newest first within `chars`; turns in `skip` are left out. → (windows oldest
    first, windows left out because every turn was already in `skip`)."""
    pattern = re.compile(rf"(?<![A-Za-z0-9]){re.escape(core)}(?![A-Za-z0-9])")
    skip = skip or set()
    windows, used, shown_above = [], 0, 0
    for conv in convs[:max(0, sessions)]:
        found = read(conv)
        hits = [i for i, e in enumerate(found)
                if pattern.search(e.text if e.who != "other" else " ".join(e.senders))]
        spans: list[list[int]] = []
        for i in hits:
            start, end = max(0, i - 1), min(len(found) - 1, i + 1)
            if spans and start <= spans[-1][1] + 1:
                spans[-1][1] = max(spans[-1][1], end)
            else:
                spans.append([start, end])
        for start, end in reversed(spans):
            chunk = [e for e in found[start:end + 1] if (e.sid, e.seq) not in skip]
            if not chunk:
                shown_above += 1
                continue
            size = sum(len(block(e, per_turn)) + 2 for e in chunk)
            if used + size > chars:
                return list(reversed(windows)), shown_above
            windows.append((conv, chunk))
            used += size
    return list(reversed(windows)), shown_above


def _day(conv: Conversation, entries_: list[Entry]) -> str:
    ts = entries_[0].ts if entries_ else conv.last_at
    return datetime.fromtimestamp(ts / 1000, NY).strftime("%Y-%m-%d") if ts else ""


def render_recent(picked, info: dict, *, per_turn: int, newest: Conversation | None = None) -> str:
    lines = []
    for conv, found, whole in picked:
        mark = " (newest)" if newest is not None and conv.id == newest.id else ""
        lines.append(f"### {conv.name}{mark} · {_day(conv, found)} · {conv.id}"
                     + ("" if whole else f" · from {_clock(found[0].ts)}; earlier turns not shown"))
        lines += [block(e, per_turn) + "\n" for e in found]
    if info.get("live") == "off":
        lines.append(f"(Live read off: {info.get('reason')}; History's copy is up to 15 minutes behind.)")
    return "\n".join(lines).rstrip() or "No Manager conversation could be read."


def render_about(core: str, windows, shown_above: int, *, per_turn: int) -> str:
    lines, last = [], None
    for conv, chunk in windows:
        if conv.id != last:
            lines.append(f"### {conv.name} · {_day(conv, chunk)} · {conv.id}")
            last = conv.id
        lines += [block(e, per_turn) + "\n" for e in chunk]
        lines.append("…\n")
    if shown_above:
        lines.append(f"({shown_above} more passage{'' if shown_above == 1 else 's'} naming it already shown above.)")
    return "\n".join(lines).rstrip() or f"No Manager turn in the conversations read names [ap:{core}]."


def settings(cfg: dict | None = None, **overrides) -> dict:
    """The feed's budgets: DEFAULTS, then config's `desk_feed`, then explicit overrides that are not None."""
    merged = {**DEFAULTS, **((cfg or {}).get("desk_feed") or {})}
    merged.update({k: v for k, v in overrides.items() if v is not None})
    return merged


def core_of(program) -> str | None:
    match = re.search(r"\[ap:([A-Za-z0-9]{4,8})\]", str(program or "")) or re.fullmatch(
        r"([A-Z0-9]{4,8})", str(program or ""))
    return match.group(1) if match else None


# @beacon[
#   id=opc-memory@manager_select,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Select the Desk's recent conversation and per-program neighbouring turns through the shared Claude and Neon live readers or archived History, preserving the existing session and character budgets and exact references. Native discovery and turn reduction use the same Antigravity source; a failed program read never stops the others.,
# ]
def select(programs=(), *, include_recent=True, cfg: dict | None = None, now_ms=None, archive_path=None, rows=None,
           host=None, projects=None, reducer=None, read=None, agy=None, **overrides) -> dict:
    """→ {budget, info, newest, recent: [(conversation, entries, whole?)], programs: [{core, windows, above, error,
    skipped}]}. The same Antigravity source supplies discovery and turns. Raises only when History cannot be listed."""
    budget = settings(cfg, **overrides)
    convs, info = conversations(now_ms=now_ms, archive_path=archive_path, rows=rows, host=host, projects=projects,
                                agy=agy)
    reader = Reader(archive_path=archive_path, reducer=reducer, read=read, agy=agy)
    picked = recent(convs, reader, chars=budget["recent_chars"], sessions=budget["recent_sessions"],
                    per_turn=budget["per_turn"]) if include_recent else []
    shown = {(e.sid, e.seq) for _, found, _ in picked for e in found}
    cores, sections, left = [], [], budget["programs_chars"]
    for program in programs:
        core = core_of(program)
        if core and core not in cores:
            cores.append(core)
    for core in cores:
        section = {"core": core, "windows": [], "above": 0, "error": None, "skipped": False}
        allowance = min(budget["program_chars"], left)
        if allowance <= 0:
            section["skipped"] = True
        else:
            try:
                section["windows"], section["above"] = about(
                    convs, reader, core, chars=allowance, sessions=budget["program_sessions"],
                    per_turn=budget["per_turn"], skip=shown)
                left -= sum(len(block(e, budget["per_turn"])) + 2 for _, chunk in section["windows"] for e in chunk)
            except Exception as error:   # one program's failure never stops the others
                section["error"] = f"{type(error).__name__}: {str(error)[:160]}"
        sections.append(section)
    return {"budget": budget, "info": info, "newest": convs[0] if convs else None, "recent": picked,
            "programs": sections, "include_recent": include_recent}


def render(selection: dict) -> str:
    """The selection as Markdown: the recent conversation, then one section per program."""
    per_turn = selection["budget"]["per_turn"]
    parts = []
    if selection["include_recent"]:
        parts += ["## Dan's recent conversation with the Manager",
                  render_recent(selection["recent"], selection["info"], per_turn=per_turn,
                                newest=selection["newest"])]
    for section in selection["programs"]:
        core = section["core"]
        head = f"## The Manager's recent turns about [ap:{core}]\n"
        if section["skipped"]:
            parts.append(head + f"(Not read: the budget for programs is spent; "
                                f"`oc.sh desk conversation --program \"[ap:{core}]\"` reads them.)")
        elif section["error"]:
            parts.append(head + f"(Could not be read: {section['error']})")
        else:
            parts.append(head + render_about(core, section["windows"], section["above"], per_turn=per_turn))
    return "\n\n".join(parts)


def desk_feed(programs=(), **kwargs) -> str:
    """The Desk's default run input: select() rendered; never raises (an unreadable source is one line)."""
    try:
        return render(select(programs, **kwargs))
    except Exception as error:   # never stop a Desk run for want of its context
        return (f"Dan's recent conversation with the Manager could not be read ({type(error).__name__}: "
                f"{str(error)[:200]}); try `oc.sh desk conversation`, or go on without it.")


def _row(e: Entry) -> dict:
    row = {"session": e.session, "sid": e.sid, "seq": e.seq, "ts": e.ts, "who": e.who}
    if e.who == "other":
        row.update(count=e.count, until=e.until, senders=e.senders)
    else:
        row.update(text=e.text, **({"ref": e.ref} if e.ref else {}), **({"label": e.label} if e.label else {}))
    return row


def as_json(selection: dict) -> dict:
    """The selection as plain rows, for `oc.sh desk conversation --json`."""
    return {"live": selection["info"], "budget": selection["budget"],
            "recent": [_row(e) for _, found, _ in selection["recent"] for e in found],
            "programs": {s["core"]: {"rows": [_row(e) for _, chunk in s["windows"] for e in chunk],
                                     "shown_above": s["above"], "error": s["error"], "skipped": s["skipped"]}
                         for s in selection["programs"]}}
