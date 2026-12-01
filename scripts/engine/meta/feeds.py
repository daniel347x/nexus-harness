"""Meta's feeds (spec [ap:VXED27] §6): the three change feeds it reads each pass from a cursor, and the records it
reads only on a change. Each is a port with a production adapter (the live sources, read-only, imported lazily) and an
in-memory adapter (tests and the budgets).

- **Claude** (``ClaudeFeed``): the host Catalog's card versions (``client.ask_changes``), paged while ``has_more``;
  its cursor is the card version and the Catalog's ``store`` identity (a changed store is a reset: resync from 0).
  On a change only: one input's send stamp (the host ``receipt``) and one ``state`` read (``oc_claude.seat_phase``).
- **OpenCode** (``OpenCodeFeed``): the session list newest-updated first, page by page until ``time.updated`` reaches
  the cursor, and the active set once; on a change only: the newest user messages and ``oc_seat.wait_phase``.
- **Workflowy** (``JournalFeed``): the daemon's write journal (``oc_export.Journal``), whole lines from a
  ``file:offset`` cursor, across the month's file boundary.
- **Records** (``Records``): a program root's note and registry, its children's titles, a socket's note, its 📇 card
  (the Library's local file): the reads a journal line (or a fresh question) triggers.

``read_claude`` · ``read_opencode`` · ``read_journal`` hold the cursor rules; each returns a ``FeedRead``. A feed
that raises is the caller's to mark ``silent`` (it decides nothing). Nothing here writes anywhere.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

CLAUDE_LIMIT = 200          # cards per Catalog page (§6)
CLAUDE_PAGES = 5            # pages per pass at most: a cold start catches up over passes, never one long one
OPENCODE_PAGES = 3          # session-list pages per pass at most (200 each)
INPUT_WALK = (5, 20, 100)   # newest user messages read to find the last one seen, widening (OpenCode)


@dataclass
class FeedRead:
    items: list
    cursor: Any
    reset: bool = False
    complete: bool = True               # False: more to read next pass (a page cap was reached)
    extra: dict = field(default_factory=dict)


# ------------------------------------------------------------------ the cursor rules

def read_claude(port, cursor: dict | None, *, limit: int = CLAUDE_LIMIT, pages: int = CLAUDE_PAGES) -> FeedRead:
    """Every card changed since the cursor's version, in version order. A Catalog whose ``store`` identity changed
    is a reset: the read starts again from 0. An old host's fallback answer (no version) is a full resync each time."""
    since = int((cursor or {}).get("v") or 0)
    known = (cursor or {}).get("store")
    page = port.changes(since, limit)
    reset = False
    if known is not None and page.get("store") != known:
        reset, since = True, 0
        page = port.changes(0, limit)
    rows = list(page.get("rows") or [])
    n = 1
    while page.get("has_more") and page.get("version") is not None and n < pages:
        page = port.changes(int(page["version"]), limit)
        rows.extend(page.get("rows") or [])
        n += 1
    version = page.get("version")
    return FeedRead(rows, {"v": int(version) if version is not None else 0, "store": page.get("store")},
                    reset=reset or bool(page.get("fallback")), complete=not page.get("has_more"))


def read_opencode(port, cursor: float | None, *, pages: int = OPENCODE_PAGES) -> FeedRead:
    """Every session written since the cursor (its newest ``time.updated`` seen, ms), newest first, stopping at the
    first one at or before the cursor; the active set once (``extra['active']``)."""
    floor = float(cursor or 0)
    newest, out, token, stopped = floor, [], None, False
    for _ in range(pages):
        sessions, token = port.page(token)
        for s in sessions:
            updated = float(((s.get("time") or {}).get("updated")) or 0)
            if cursor and updated < floor:
                stopped = True
                break
            out.append(s)
            newest = max(newest, updated)
        if stopped or not token:
            break
    return FeedRead(out, newest, complete=stopped or not token, extra={"active": set(port.active())})


def read_journal(port, cursor: str | None) -> FeedRead:
    """Whole journal lines after the cursor. An empty cursor (a cold start) starts at the journal's end."""
    if not cursor:
        return FeedRead([], port.end())
    lines, after = port.read(cursor)
    return FeedRead([entry for _, entry in lines], after)


def _after(message: dict, after: float | None) -> bool:
    """A message created after ``after`` (epoch seconds); every message when there is no baseline."""
    created = float(((message.get("time") or {}).get("created")) or 0) / 1000
    return after is None or created > float(after)


# ------------------------------------------------------------------ in-memory adapters (tests, budgets)

class MemoryClaude:
    """Cards with versions in one Catalog ``store``; ``put`` writes a card at the next version."""

    def __init__(self, cards=(), *, store: str = "store-1"):
        self.store, self.version, self.cards = store, 0, {}
        self.receipts: dict[tuple[str, str], dict] = {}
        self.records: dict[str, dict] = {}
        self.inputs_seen: dict[str, list[str]] = {}
        self.unreadable: set = set()          # sessions whose earlier inputs cannot be read one by one
        for card in cards:
            self.put(card)

    def put(self, card: dict) -> dict:
        self.version += 1
        self.cards[card["id"]] = {**card, "_v": self.version}
        uuid_ = card.get("last_input_uuid")
        if uuid_ and uuid_ not in self.inputs_seen.setdefault(card["id"], []):
            self.inputs_seen[card["id"]].append(uuid_)
        return self.cards[card["id"]]

    def take_input(self, sid: str, uuid_: str, stamp: dict | None, **card) -> None:
        """One input reaches ``sid``: its receipt is kept, and the card moves only when ``card`` fields are given."""
        self.receipts[(sid, uuid_)] = {"stamp": stamp} if stamp is not None else {}
        self.inputs_seen.setdefault(sid, []).append(uuid_)
        if card:
            self.put({**self.cards[sid], "last_input_uuid": uuid_, **card})

    def changes(self, since: int, limit: int) -> dict:
        rows = sorted((c for c in self.cards.values() if c["_v"] > since), key=lambda c: c["_v"])
        more = len(rows) > limit
        rows = rows[:limit]
        version = rows[-1]["_v"] if more else self.version
        return {"rows": [{k: v for k, v in r.items() if k != "_v"} for r in rows], "has_more": more,
                "version": version, "store": self.store}

    def inputs(self, sid: str, seen: str | None, newest: str | None, *, after=None) -> tuple[list[dict], bool]:
        order = self.inputs_seen.get(sid, [])
        start = order.index(seen) + 1 if seen in order else max(0, order.index(newest) if newest in order else 0)
        taken = order[start:order.index(newest) + 1] if newest in order else [newest]
        if sid in self.unreadable:
            return [{"id": newest, "stamp": (self.receipts.get((sid, newest)) or {}).get("stamp"), "read": True}], \
                len(taken) <= 1
        return [{"id": u, "stamp": (self.receipts.get((sid, u)) or {}).get("stamp"), "read": (sid, u) in self.receipts}
                for u in taken], True

    def phase(self, sid: str) -> tuple[str, list[str]]:
        record = self.records.get(sid)
        if record is None:
            card = self.cards.get(sid) or {}
            return ("gone", ["unknown to the host"]) if not card else (
                ("running", []) if card.get("busy") else ("done", []))
        return record.get("phase", "done"), list(record.get("reasons") or [])

    def session(self, sid: str) -> dict | None:
        card = self.cards.get(sid)
        return {k: v for k, v in card.items() if k != "_v"} if card else None

    def select(self, by: str, value: str) -> list[dict]:
        return [{k: v for k, v in c.items() if k != "_v"} for c in self.cards.values() if _matches(c, by, value)]


def _matches(card: dict, by: str, value: str) -> bool:
    if by == "program":
        return _core(card.get("program") or (card.get("labels") or {}).get("program_core")) == _core(value)
    return _core(card.get(by)) == _core(value) if by == "socket" else card.get(by) == value


class MemoryOpenCode:
    """Sessions (the server's shape), the active set, and each session's user messages (oldest first)."""

    def __init__(self, sessions=(), *, page_size: int = 200):
        self.sessions = {s["id"]: s for s in sessions}
        self.busy: set = set()
        self.messages: dict[str, list[dict]] = {}
        self.phases: dict[str, tuple[str, str | None]] = {}
        self.page_size = page_size
        self.pages_read = 0

    def write(self, session: dict) -> None:
        self.sessions[session["id"]] = session

    def page(self, token):
        ordered = sorted(self.sessions.values(), key=lambda s: -float((s.get("time") or {}).get("updated") or 0))
        start = int(token or 0)
        self.pages_read += 1
        chunk = ordered[start:start + self.page_size]
        return chunk, (start + self.page_size if start + self.page_size < len(ordered) else None)

    def active(self):
        return set(self.busy)

    def inputs(self, sid: str, seen: str | None, newest: str | None, *, after=None) -> tuple[list[dict], bool]:
        order = [m for m in self.messages.get(sid, []) if seen is not None or _after(m, after)]
        ids = [m["id"] for m in order]
        start = ids.index(seen) + 1 if seen in ids else 0
        end = ids.index(newest) + 1 if newest in ids else len(ids)
        return [{"id": m["id"], "stamp": m, "read": True} for m in order[start:end]], seen is None or seen in ids

    def phase(self, sid: str) -> tuple[str, list[str]]:
        if sid not in self.sessions:
            return "gone", ["its OpenCode session is gone"]
        phase, reason = self.phases.get(sid, ("running" if sid in self.busy else "done", None))
        return phase, [reason] if reason else []

    def session(self, sid: str) -> dict | None:
        return self.sessions.get(sid)

    def select(self, by: str, value: str) -> list[dict]:
        return [s for s in self.sessions.values() if _core(((s.get("metadata") or {}).get(by))) == _core(value)]


class MemoryJournal:
    """The write journal as lines; the cursor is the index of the next line (``file:offset`` in production)."""

    def __init__(self, lines=()):
        self.lines = list(lines)

    def append(self, entry: dict) -> None:
        self.lines.append(entry)

    def end(self) -> str:
        return f"memory:{len(self.lines)}"

    def read(self, cursor: str):
        start = int(str(cursor).rpartition(":")[2] or 0)
        return [(f"memory:{i}", e) for i, e in enumerate(self.lines[start:], start)], f"memory:{len(self.lines)}"


class MemoryRecords:
    """Program roots (name, note, registry rows, children), sockets (title, note, created) and 📇 cards (the Library's
    card as ``ProgramCards.load`` returns it), by handle. ``reads`` counts Workflowy reads; a card is a local file."""

    def __init__(self):
        self.roots: dict[str, dict] = {}
        self.sockets: dict[str, dict] = {}
        self.cards: dict[str, dict] = {}
        self.reads = 0
        self.card_reads = 0

    def card(self, handle: str) -> dict | None:
        self.card_reads += 1
        found = self.cards.get(_handle(handle))
        if isinstance(found, Exception):
            raise found
        return found

    def root(self, handle: str) -> dict | None:
        self.reads += 1
        return self.roots.get(_handle(handle))

    def registry(self, handle: str, note: str | None = None) -> list[dict]:
        self.reads += 1
        return list((self.roots.get(_handle(handle)) or {}).get("registry") or [])

    def children(self, handle: str) -> list[dict]:
        self.reads += 1
        return list((self.roots.get(_handle(handle)) or {}).get("children") or [])

    def socket(self, handle: str) -> dict | None:
        self.reads += 1
        return self.sockets.get(_handle(handle))


# ------------------------------------------------------------------ production adapters (read-only, lazy imports)

class HostClaude:
    """The live Claude host: one connection per pass, a view's single fast attempt (``wait=False``)."""

    def __init__(self):
        self._call = None

    def _host(self):
        if self._call is None:
            import oc_claude
            from oc_claude_view import observer_call
            self._call = observer_call(oc_claude.connect(require_seats=False, wait=False))
        return self._call

    def changes(self, since: int, limit: int) -> dict:
        from claude_headless.client import ask_changes
        return ask_changes(self._host(), since, fields="card", limit=limit)

    def inputs(self, sid: str, seen: str | None, newest: str | None, *, after=None) -> tuple[list[dict], bool]:
        # The host keeps one receipt per input, read by its uuid; it lists no inputs between two uuids, so only the
        # newest is read. Whether an earlier one was taken unseen is S0's to confirm on the live host (§30.2).
        try:
            receipt = self._host()("receipt", execution_id=sid, message_uuid=newest) or None
        except Exception:  # noqa: BLE001 — its stamp unread: the cause is unknown
            return [{"id": newest, "stamp": None, "read": False}], True
        return [{"id": newest, "stamp": (receipt or {}).get("stamp"), "read": receipt is not None}], True

    def phase(self, sid: str) -> tuple[str, list[str]]:
        import oc_claude
        try:
            record = self._host()("state", execution_id=sid)
        except Exception as error:  # noqa: BLE001
            if "unknown exact execution ID" in str(error):
                return "gone", ["its Claude session is gone"]
            return "unknown", [f"the host is unreadable ({' '.join(str(error).split())[:120]})"]
        if not isinstance(record, dict):
            return "unknown", ["the host returned no session record"]
        if record.get("archived"):
            return "gone", ["its Claude session is archived"]
        phase, reasons = oc_claude.seat_phase(record)
        if (phase in ("running", "starting") and record.get("native_session_state") == "idle"
                and not record.get("pending_message_uuids")
                and (record.get("background_tasks") or record.get("background_unsettled"))):
            return "waiting", list(reasons)
        return phase, list(reasons)

    def session(self, sid: str) -> dict | None:
        from claude_headless.client import ask_session
        try:
            answer = ask_session(self._host(), sid, fields="card")
        except Exception as error:  # noqa: BLE001
            if "unknown" in str(error).lower():
                return None
            raise
        return answer.get("row") if isinstance(answer, dict) and "row" in answer else answer

    def select(self, by: str, value: str) -> list[dict]:
        from claude_headless.client import ask_inventory
        from oc_claude_view import pages
        # every page of the host's inventory by one key, each card checked against the key it was asked by
        return [c for c in pages(ask_inventory, self._host(), by, value, fields="card") if _matches(c, by, value)]


class ServerOpenCode:
    """The live OpenCode server: the session list page by page (newest updated first), the active set."""

    def page(self, token):
        import urllib.parse
        from oc_client import PAGE, OpenCodeError, oc_raw
        query = urllib.parse.urlencode({"cursor": token, "limit": PAGE} if token else {"limit": PAGE})
        status, parsed = oc_raw("GET", f"/api/session?{query}", None, 60)
        if status >= 400:
            raise OpenCodeError(status, "", str(parsed)[:300])
        data = (parsed or {}).get("data") or []
        nxt = ((parsed or {}).get("cursor") or {}).get("next")
        return data, (nxt if nxt and len(data) >= PAGE else None)

    def active(self):
        from oc_client import oc_get
        return set((oc_get("/api/session/active", timeout=20) or {}).keys())

    def inputs(self, sid: str, seen: str | None, newest: str | None, *, after=None) -> tuple[list[dict], bool]:
        from oc_client import oc_recent_messages
        for n in INPUT_WALK:
            messages = [m for m in reversed(oc_recent_messages(sid, n, type="user") or [])   # oldest first
                        if seen is not None or _after(m, after)]
            ids = [m.get("id") for m in messages]
            if seen in ids or seen is None or len(messages) < n:
                start = ids.index(seen) + 1 if seen in ids else 0
                end = ids.index(newest) + 1 if newest in ids else len(ids)
                return [{"id": m.get("id"), "stamp": m, "read": True} for m in messages[start:end]], \
                    seen is None or seen in ids or len(messages) < n
        tail = messages[-1:] if messages else []
        return [{"id": m.get("id"), "stamp": m, "read": True} for m in tail], False

    def phase(self, sid: str) -> tuple[str, list[str]]:
        from oc_seat import wait_phase
        phase, _, reason = wait_phase(sid)
        if phase == "running" and reason:
            return "waiting", [reason]
        return phase, [reason] if reason else []

    def session(self, sid: str) -> dict | None:
        from oc_client import OpenCodeError, oc_session
        try:
            return oc_session(sid)
        except OpenCodeError as error:
            if getattr(error, "status", None) == 404:
                return None
            raise

    def select(self, by: str, value: str) -> list[dict]:
        from oc_client import oc_sessions
        return [s for s in oc_sessions() if _core(((s.get("metadata") or {}).get(by))) == _core(value)]


class LibraryJournal:
    """The daemon's write journal in the Manager Library (``workflowy/state/activity-YYYY-MM.jsonl``)."""

    def __init__(self, folder=None):
        self.folder = folder

    def _journal(self):
        import oc_export
        return oc_export.Journal(self.folder if self.folder is not None else oc_export.journal_folder())

    def end(self):
        return self._journal().end()

    def read(self, cursor):
        return self._journal().read(cursor)


class WorkflowyRecords:
    """A program's records through the Workflowy client (reads only: ``node.read``, the registry reader, a
    headings-only child listing), and its 📇 card from the Library's local file."""

    _cards = None

    def card(self, handle: str) -> dict | None:
        """The program's 📇 card as every reader sees it (``program_cards.ProgramCards().load``: the Library's local
        file, mtime-cached; it never touches Workflowy)."""
        if self._cards is None:
            from program_cards import ProgramCards
            self._cards = ProgramCards()
        return self._cards.load(handle)

    def _run(self, work):
        import asyncio
        from oc_common import Workflowy

        async def go():
            async with Workflowy(lightweight=True) as wf:
                return await work(wf)
        return asyncio.run(go())

    def root(self, handle: str) -> dict | None:
        async def work(wf):
            import json
            text = await wf.read_note_text(handle)
            if text.startswith("{") and '"error"' in text[:200]:
                return None
            first, _, note = text.partition("\n")
            uuid = None
            try:   # the node's UUID, which the write journal names (node.resolve: a read)
                uuid = (json.loads(await wf.call("node", "resolve", {"node_handle": handle})) or {}).get("uuid")
            except Exception:  # noqa: BLE001 — unresolved: its journal lines are not matched until it is
                uuid = None
            return {"name": first, "note": note, "id": uuid}
        return self._run(work)

    def registry(self, handle: str, note: str | None = None) -> list[dict]:
        from oc_registry import read_registry

        async def work(wf):
            text = note if note is not None else (await wf.read_note(handle))[1]
            return (await read_registry(wf, text, history=True))[1]
        return self._run(work)

    def children(self, handle: str) -> list[dict]:
        from oc_common import cached_children

        async def work(wf):
            return (await cached_children(wf, handle))[1]
        return self._run(work)

    def socket(self, handle: str) -> dict | None:
        return self.root(handle)


def production() -> dict:
    """The live adapters: {claude, opencode, journal, records}."""
    return {"claude": HostClaude(), "opencode": ServerOpenCode(), "journal": LibraryJournal(),
            "records": WorkflowyRecords()}


def _core(value) -> str | None:
    import re
    m = re.search(r"\[?ap:([A-Za-z0-9]+)\]?", str(value or ""))
    return m.group(1).upper() if m else (str(value).strip() or None) if value else None


def _handle(value) -> str:
    core = _core(value)
    return f"[ap:{core}]" if core and len(core) <= 8 and core.isalnum() else str(value)
