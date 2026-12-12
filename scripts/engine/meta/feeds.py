"""Meta's feeds (spec [ap:VXED27] §6): the three change feeds it reads each pass from a cursor, and the records it
reads only on a change. Each is a port with a production adapter (the live sources, read-only, imported lazily) and an
in-memory adapter (tests and the budgets).

- **Claude** (``ClaudeFeed``): the host Catalog's card versions (``client.ask_changes``), paged while ``has_more``;
  its cursor is the card version and the Catalog's ``store`` identity (a changed store is a reset: resync from 0).
  On a change only: every input since the last seen (the host's ``replay`` of the session's events lists each
  one's ``stdin_intent``; its ``receipt`` gives its send stamp) and its turn end.
- **OpenCode** (``OpenCodeFeed``): the session list newest-updated first, page by page until ``time.updated`` reaches
  the cursor, and the active set once; the older pages a long list left, a few a pass (``read_backfill``); on a
  change only: the newest user messages and its turn end.
- **A session's state** is its ``card/1`` (P3 [ap:Y1I5DT] E2.1), never a phase read of its own: Claude's and Neon's
  ride on the rows their feeds already read (the Catalog's card, the host's stored card), projected by part 2's
  adapters (``session_card.from_claude_row``, ``from_neon_body``) in Meta's row builders; OpenCode's is written by
  Program Core's card writer, one fresh observation (``ServerOpenCode.card``: ``engine.meta.opencode.observe``).
  Meta reads every one through ``rules.reading`` and ``rules.turn_ended``.
- **Antigravity** (``HostAntigravity``, Neon Piece 1 [ap:IA22MR] §3.3, contract [ap:BSHD66]): the host's stored native
  cards (``changes``), the Claude catalog's cursor rule in Antigravity's own key space (``read_antigravity``); on a
  change only, the stored input receipts. Stored facts only, never the host's ``state``; a host
  that does not advertise ``antigravity_feed`` raises ``FeedUnsupported``: the feed is not offered, and decides nothing.
- **Workflowy** (``JournalFeed``): the daemon's write journal (``oc_export.Journal``), whole lines from a
  ``file:offset`` cursor, across the month's file boundary.
- **Records** (``Records``): a program root's note and registry, its children's titles, a socket's note, its 📇 card
  (the Library's local file): the reads a journal line (or a fresh question) triggers.
- **History** (``History``, spec §5 M8, §30.8): the sessions History pruned from their backends, each under the program
  it archived them under (``pruned(handle)``): the members no backend can list any more. Read by a program question,
  never by the step.

``read_claude`` · ``read_opencode`` · ``read_backfill`` · ``read_journal`` hold the cursor rules; each returns a ``FeedRead``. A feed
that raises is the caller's to mark ``silent`` (it decides nothing). Nothing here writes anywhere.
"""
from __future__ import annotations

import copy
import time
from dataclasses import dataclass, field
from typing import Any

CLAUDE_LIMIT = 200         # cards per Catalog page (§6)
CLAUDE_PAGES = 5            # pages per pass at most: a cold start catches up over passes, never one long one
OPENCODE_PAGES = 3          # session-list pages per pass at most (200 each)
OPENCODE_BACKFILL_PAGES = 2  # older pages a pass reads at most while a backfill drains (§6: a cold start reads every
                             # session, over passes; each pass stays within its 1 s budget)
INPUT_WALK = (5, 20, 100)   # newest user messages read to find the last one seen, widening (OpenCode)
RECENT_MESSAGES = 10        # newest messages the card writer reads (OpenCode): the closing marker and the newest turn
# Claude's inputs between two passes (§30.2): the host's replay of one session's events, every stream frame included
# (about 20 a second while a turn streams), so a walk starts as late as is safe and stops at the newest input.
REPLAY_LIMIT = 500          # events per replay page: the host's own cap
REPLAY_PAGES = 20           # pages one read walks at most (10,000 events, minutes of streaming): past them, doubt
REPLAY_STEP = 2048          # the first step back from the newest input's own event, in the host's event numbers (every
                            # session's), doubled until an older event of this session is found: a few probes
REPLAY_SLACK = 30.0         # seconds a walk starts before the card Meta last indexed: a wall-clock step on the host
AGY_LIMIT = 200             # Antigravity cards per host page (Piece 1, [ap:IA22MR] §3.3)
AGY_PAGES = 5               # pages per pass at most: a cold start catches up over passes, as Claude's does
AGY_ABSENT = "host predates antigravity_feed"   # why the feed is not offered (its cursor row says so: silent)


class FeedUnsupported(RuntimeError):
    """A source that does not offer this feed (a host that predates it, or no adapter): the feed is not offered. Its
    cursor row says why; it is no error (the keeper's report stays clean) and it decides nothing."""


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


# @beacon[
#   id=engine-meta@read_antigravity,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=The Antigravity feed's cursor rule (Neon Piece 1 IA22MR §3.3, contract BSHD66 Q2): the host's stored cards changed since the cursor's version in (version, execution) order, at most AGY_PAGES pages of AGY_LIMIT. The host's changes is the Claude catalog's contract in Antigravity's own key space, so read_claude's one rule reads it: complete through the last row while has_more is set, else the store's own version; a changed store identity is a reset (resync from 0). → FeedRead.,
# ]
def read_antigravity(port, cursor: dict | None, *, limit: int = AGY_LIMIT, pages: int = AGY_PAGES) -> FeedRead:
    """Every Antigravity card changed since the cursor's version (``read_claude``'s rule, the same contract)."""
    return read_claude(port, cursor, limit=limit, pages=pages)


def read_opencode(port, cursor: float | None, *, pages: int = OPENCODE_PAGES) -> FeedRead:
    """Every session written since the cursor (its newest ``time.updated`` seen, ms), newest first, stopping at the
    first one at or before the cursor; the active set once (``extra['active']``). A list longer than ``pages`` (a cold
    start: every session; a long outage) leaves the rest to ``read_backfill``: ``extra['backfill']`` is the page token
    it starts from and ``extra['floor']`` the cursor it stops at (None: the list's end, as on a cold start)."""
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
    rest = token if token and not stopped else None
    return FeedRead(out, newest, complete=rest is None,
                    extra={"active": set(port.active()), "backfill": rest, "floor": floor if cursor else None})


# @beacon[
#   id=engine-meta@read_backfill,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=The OpenCode list's older pages (spec VXED27 §6: the index holds every session, whatever its age): from a page token (where a newest-first read stopped; None, the list's first page) at most OPENCODE_BACKFILL_PAGES a call, newest updated first, down to the floor (the cursor that read began from; None, the list's end). Meta._backfill keeps the token in meta_cursors (opencode.backfill), so a drain resumes across a keeper restart. → FeedRead (cursor: the next token, None when drained).,
# ]
def read_backfill(port, token: str | None, floor: float | None = None, *,
                  pages: int = OPENCODE_BACKFILL_PAGES) -> FeedRead:
    out, stopped = [], False
    for _ in range(pages):
        sessions, token = port.page(token)
        for s in sessions:
            if floor is not None and float(((s.get("time") or {}).get("updated")) or 0) < floor:
                stopped = True
                break
            out.append(s)
        if stopped or not token:
            break
    rest = token if token and not stopped else None
    return FeedRead(out, rest, complete=rest is None)


def read_journal(port, cursor: str | None) -> FeedRead:
    """Whole journal lines, including birth facts unchanged; cold starts begin at the end.

    Non-object lines cannot be read as writes and are ignored. A malformed birth
    never removes the enclosing write: its existing inference still runs.
    """
    if not cursor:
        return FeedRead([], port.end())
    lines, after = port.read(cursor)
    return FeedRead([entry for _, entry in lines if isinstance(entry, dict)], after)


def _after(message: dict, after: float | None) -> bool:
    """A message created after ``after`` (epoch seconds); every message when there is no baseline."""
    created = float(((message.get("time") or {}).get("created")) or 0) / 1000
    return after is None or created > float(after)


# ------------------------------------------------------------------ in-memory adapters (tests, budgets)

class MemoryClaude:
    """Cards with versions in one Catalog ``store``; ``put`` writes a card at the next version, with its Catalog row
    (its ``card1`` included) written then, as the host's card writer writes a card when its record changes: a read
    answers the row as written, never builds it (``_answer``)."""

    def __init__(self, cards=(), *, store: str = "store-1"):
        self.store, self.version, self.cards = store, 0, {}
        self.receipts: dict[tuple[str, str], dict] = {}
        self.records: dict[str, dict] = {}
        self.inputs_seen: dict[str, list[str]] = {}
        self.unreadable: set = set()          # sessions whose earlier inputs cannot be read one by one
        self._written: dict[str, tuple] = {}  # each card's Catalog row as written: (its version, its record then, row)
        for card in cards:
            self.put(card)

    def put(self, card: dict) -> dict:
        self.version += 1
        stored = self.cards[card["id"]] = {**card, "_v": self.version}
        uuid_ = card.get("last_input_uuid")
        if uuid_ and uuid_ not in self.inputs_seen.setdefault(card["id"], []):
            self.inputs_seen[card["id"]].append(uuid_)
        try:
            self._answer(stored)          # its row is written with the card, as the host's writer writes it
        except Exception:  # noqa: BLE001 — a row its writer cannot build is built at its read, and fails there
            self._written.pop(card["id"], None)
        return stored

    def _answer(self, card: dict) -> dict:
        """``card``'s Catalog row as written (``_row``): written again only when the card's version or its scripted
        turn end in ``records`` (the test's script of the host's record) moved since. Each read gets its own top-level
        dicts; the ``card1`` is the one written, as a stored card's is."""
        record = self.records.get(card["id"])
        written = self._written.get(card["id"])
        if written is None or written[0] != card["_v"] or written[1] != record:
            written = self._written[card["id"]] = (card["_v"], copy.deepcopy(record), self._row(card))
        row = written[2]
        return {**row, "card": dict(row["card"])} if isinstance(row.get("card"), dict) else dict(row)

    def take_input(self, sid: str, uuid_: str, stamp: dict | None, **card) -> None:
        """One input reaches ``sid``: its receipt is kept, and the card moves only when ``card`` fields are given."""
        self.receipts[(sid, uuid_)] = {"stamp": stamp} if stamp is not None else {}
        self.inputs_seen.setdefault(sid, []).append(uuid_)
        if card:
            self.put({**self.cards[sid], "last_input_uuid": uuid_, **card})

    def _row(self, card: dict) -> dict:
        """One card as the Catalog answers it once H2.1 is live (DECISION [ap:4X79SU] items 4, 5), built when it is
        written (``_answer``): its body with ``card1`` (the double of the host's writer, from the test's fields: a
        scripted turn end in ``records`` first, else archived, waiting, busy) and the five columns
        ``session_card.from_claude_row`` reads (version, record_rowid, session_rowid, resident, settled_at), flat in the
        body and current. The body also rides under ``card``, the form today's constructor reads, until its flat form
        (H2.1-wire) lands."""
        body = {k: v for k, v in card.items() if k != "_v"}
        record = self.records.get(card["id"]) or {}
        phase = record.get("phase") or ("gone" if card.get("archived") else "waiting" if card.get("waiting") else
                                         "running" if card.get("busy") else "done")
        body["card1"] = double_card(card["id"], "claude", phase, owner=card.get("owner"), labels=card.get("labels"),
                                    identity=body, holds=card.get("holds"), close=card.get("close"),
                                    decider=card.get("decider"), items=card.get("items"),
                                    generation=card.get("generation"))
        return {**body, "card": dict(body), "version": card["_v"], "record_rowid": card["_v"], "session_rowid": card["_v"],
                "resident": 0 if card.get("owner") == "gone" else 1, "settled_at": None}

    def changes(self, since: int, limit: int) -> dict:
        rows = sorted((c for c in self.cards.values() if c["_v"] > since), key=lambda c: c["_v"])
        more = len(rows) > limit
        rows = rows[:limit]
        version = rows[-1]["_v"] if more else self.version
        return {"rows": [self._answer(r) for r in rows], "has_more": more, "version": version, "store": self.store}

    def inputs(self, sid: str, seen: str | None, newest: str | None, *, after=None) -> tuple[list[dict], bool]:
        order = self.inputs_seen.get(sid, [])
        start = order.index(seen) + 1 if seen in order else max(0, order.index(newest) if newest in order else 0)
        taken = order[start:order.index(newest) + 1] if newest in order else [newest]
        if sid in self.unreadable:
            return [{"id": newest, "stamp": (self.receipts.get((sid, newest)) or {}).get("stamp"), "read": True}], \
                len(taken) <= 1
        return [{"id": u, "stamp": (self.receipts.get((sid, u)) or {}).get("stamp"), "read": (sid, u) in self.receipts}
                for u in taken], True

    def session(self, sid: str) -> dict | None:
        card = self.cards.get(sid)
        return self._answer(card) if card else None

    def select(self, by: str, value: str) -> list[dict]:
        return [self._answer(c) for c in self.cards.values() if _matches(c, by, value)]


def _matches(card: dict, by: str, value: str) -> bool:
    if by == "program":
        return _core(card.get("program") or (card.get("labels") or {}).get("program_core")) == _core(value)
    return _core(card.get(by)) == _core(value) if by == "socket" else card.get(by) == value


class MemoryOpenCode:
    """Sessions (the server's shape), the active set, and each session's user messages (oldest first)."""

    def __init__(self, sessions=(), *, page_size: int = 200):
        self.sessions = {s["id"]: s for s in sessions}
        self.busy: set = set()
        self.running_shells: dict[str, list[dict]] = {}
        self.messages: dict[str, list[dict]] = {}
        self.phases: dict[str, tuple[str, str | None]] = {}
        self.inboxes: dict[str, list[dict]] = {}     # inputs accepted that no execution owns yet (a queued send)
        self.inbox_reads: list[str] = []
        self.card_reads: list[str] = []              # the sessions the card writer observed (card)
        self.page_size = page_size
        self.pages_read = 0

    def pending(self, sid: str) -> list[dict]:
        self.inbox_reads.append(sid)
        return list(self.inboxes.get(sid) or [])

    def shells_by_location(self) -> tuple[dict[str, list[dict]], set]:
        """``ServerOpenCode.shells_by_location``: the running shells, and the locations whose registry failed
        (``failed_locations``, the test's choice)."""
        return self.shells(), set(getattr(self, "failed_locations", ()))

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

    def shells(self) -> dict[str, list[dict]]:
        return {sid: list(items) for sid, items in self.running_shells.items() if items}

    def inputs(self, sid: str, seen: str | None, newest: str | None, *, after=None) -> tuple[list[dict], bool]:
        order = [m for m in self.messages.get(sid, []) if seen is not None or _after(m, after)]
        ids = [m["id"] for m in order]
        start = ids.index(seen) + 1 if seen in ids else 0
        end = ids.index(newest) + 1 if newest in ids else len(ids)
        return [{"id": m["id"], "stamp": m, "read": True} for m in order[start:end]], seen is None or seen in ids

    def card(self, sid: str, *, session: dict | None = None, active=None, shells: dict | None = None,
             failed=(), watched=None, now: float | None = None) -> dict | None:
        """``ServerOpenCode.card`` in memory: the card writer's card for the session's scripted state (``phases``
        first, else running while busy, waiting on its inbox, its shells or a watch it owns, else done; gone when the
        server no longer has it), built by ``opencode.card_of`` from the observation that state is."""
        from .opencode import Observation, card_of
        self.card_reads.append(sid)
        if sid not in self.sessions:
            return card_of(Observation("gone"), None, sid=sid, now=now or 0.0)
        session = self.sessions[sid]
        busy = sid in (self.busy if active is None else set(active))
        mine = list((shells if shells is not None else self.running_shells).get(sid) or [])
        held = watched() if watched is not None else 0
        default = ("running" if busy else "waiting" if mine or self.inboxes.get(sid) or held > 0 else "done")
        phase, reason = self.phases.get(sid, (default, None))
        marker = {"id": "msg_idle", "type": "idle", "outcome": "succeeded"}
        closed = dict(messages=[marker], witness=marker, shells=[], pending=[])
        seen = {"running": Observation("running", execution=True),
                "starting": Observation("starting", messages=[], pending=[]),
                "unknown": Observation("unknown", reason or "", pending=[]),
                "gone": Observation("gone"),
                "attention": Observation("done", **{**closed, "messages": [
                    {"id": "msg_a", "type": "assistant", "error": {"type": "scripted"}},
                    {**marker, "outcome": "interrupted"}]}),
                "failed": Observation("done", **{**closed, "messages": [
                    {"id": "msg_a", "type": "assistant", "error": {"type": "scripted"}},
                    {**marker, "outcome": "failed"}]}),
                }.get(phase)
        if seen is None and phase == "waiting":
            pending = list(self.inboxes.get(sid) or [])
            seen = (Observation("waiting", pending=pending) if pending else
                    Observation("waiting", **{**closed, "shells": mine}))
        return card_of(seen or Observation("done", **closed), session, sid=sid, now=now or 0.0)

    def session(self, sid: str) -> dict | None:
        return self.sessions.get(sid)

    def select(self, by: str, value: str) -> list[dict]:
        return [s for s in self.sessions.values() if _core(((s.get("metadata") or {}).get(by))) == _core(value)]


AGY_CARD = ("id", "execution_id", "backend", "native_session_id", "generation", "version", "agy_version", "updated_at",
            "role", "agent", "model", "effort", "program", "socket", "parent", "labels", "created", "recency",
            "last_input_uuid", "last_input_at", "owner", "durability", "state", "phase", "delivery_attention",
            "occupied", "busy", "ready", "archived", "own_turn", "fully_idle", "wake_pending", "tasks",
            "pending_inputs", "delivery", "terminal_error", "reasons")   # the merged host's AgyCard (Runtime.card), key for key


# @beacon[
#   id=engine-meta@MemoryAntigravity,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=The host's stored Antigravity reads in memory preserve native_session_id in card/1 for resumability. The test feed retains Runtime.card shapes, versioned changes and select envelopes, and ordered input receipts. Every put or receipt advances the version; HostAntigravity reads stored facts only, never state, receipt or list.,
# ]
class MemoryAntigravity:
    """Stored Antigravity records in host shapes, preserving native identity in canonical test cards."""

    def __init__(self, *, store: str = "agy-store-1", feed: bool = True):
        self.store, self.head, self.down = store, 0, False
        self.cards: dict[str, dict] = {}
        self.receipts: dict[str, list] = {}
        self.calls: list[str] = []
        self.health = {"protocol_version": 1, "antigravity": 1, "antigravity_interface": 1}
        if feed:
            self.health["antigravity_feed"] = 1

    def put(self, eid: str, **fields) -> dict:
        """One stored write of ``eid`` (any agy_put): its card at the next version, ``fields`` over its last."""
        self.head += 1
        card = {**(self.cards.get(eid) or _agy_card(eid)), **fields, "id": eid, "execution_id": eid,
                "version": self.head, "agy_version": self.head, "updated_at": fields.get("updated_at", self.head)}
        card["busy"] = card["phase"] in ("starting", "running")
        self.cards[eid] = card
        return card

    def take_input(self, eid: str, uid: str, stamp: dict | None = None, *, at: float, consumed: bool = True) -> None:
        """One input's stored receipt (its stamp as sent), and the card naming it as the newest input."""
        self.receipts.setdefault(eid, []).append({"message_uuid": uid, "generation": 1, "accepted_at": at,
                                                  "status": "responded" if consumed else "accepted",
                                                  "consumed": consumed, "completed": consumed, "stamp": stamp})
        self.put(eid, last_input_uuid=uid, last_input_at=at)

    def call(self, method: str, *, wait=None, **params):
        if self.down:
            raise ConnectionError("the host does not answer")
        if method == "health":
            return dict(self.health)
        op = params.pop("operation", None)
        if method != "antigravity" or op not in ("changes", "select", "inputs"):
            raise AssertionError(f"the antigravity feed reads stored facts only, never {method} {op}")
        self.calls.append(op)
        return getattr(self, "_" + op)(**params)

    def _row(self, card: dict) -> dict:
        """One stored card as part 1's reads answer it (§5.7): its ``card1`` published at its version (the double of
        the host's writer, from the test's fields: archived or gone, the host's phase, its owner and proved absence, a
        terminal error's category), ``card_version`` equal to ``version``, not pending. Native identity is retained."""
        row = dict(card)
        error = card.get("terminal_error") if isinstance(card.get("terminal_error"), dict) else None
        phase = "gone" if card.get("archived") else card.get("phase") or "unknown"
        if phase == "attention" and error:
            phase = "attention" if error.get("category") == "interrupted" else "failed"
        row["card1"] = double_card(card["id"], "neon", phase, owner=card.get("owner"),
                                   absence_proved=card.get("occupied") is False, labels=card.get("labels"),
                                   identity=card, holds=card.get("holds"), close=card.get("close"),
                                   decider=card.get("decider"), items=card.get("items"),
                                   error=(error or {}).get("message"), generation=card.get("generation"),
                                   native_id=card.get("native_session_id"))
        return {**row, "card_version": card["version"], "card_pending": False}

    def _changes(self, since=0, limit=200) -> dict:
        if type(since) is not int or since < 0 or type(limit) is not int or limit < 1:
            raise ValueError("since is a nonnegative version and limit a positive integer")
        rows = sorted((c for c in self.cards.values() if c["version"] > since), key=lambda c: (c["version"], c["id"]))
        more = len(rows) > limit
        rows = rows[:limit]
        return {"store": self.store, "version": rows[-1]["version"] if more else self.head, "has_more": more,
                "rows": [self._row(c) for c in rows]}

    def _select(self, by, value) -> dict:
        if by not in ("program", "socket", "parent", "execution_id") or not isinstance(value, str):
            raise ValueError("select is by program, socket, parent or execution_id, with a text value")
        key = "execution_id" if by == "execution_id" else by
        same = (lambda c: _core(c.get("socket")) == _core(value)) if by == "socket" else (lambda c: c.get(key) == value)
        return {"store": self.store, "rows": [self._row(c) for _, c in sorted(self.cards.items()) if same(c)]}

    def _inputs(self, execution_id, seen=None, newest=None) -> dict:
        if execution_id not in self.cards:
            return {"complete": False, "inputs": []}
        rows = sorted(self.receipts.get(execution_id) or [], key=lambda r: (r["accepted_at"], r["message_uuid"]))
        at = {r["message_uuid"]: i for i, r in enumerate(rows)}
        if (seen is not None and seen not in at) or (newest is not None and newest not in at):
            return {"complete": False, "inputs": []}
        start, end = (at[seen] + 1 if seen is not None else 0), (at[newest] + 1 if newest is not None else len(rows))
        if end < start:
            return {"complete": False, "inputs": []}
        return {"complete": True, "inputs": [
            {"id": r["message_uuid"], "generation": r["generation"], "accepted_at": r["accepted_at"],
             "status": r["status"], "consumed": r["consumed"], "completed": r["completed"], "stamp": r["stamp"],
             "read": r["consumed"]} for r in rows[start:end]]}


_DOUBLE_IDLE = {"coverage": "complete", "running": 0, "wake": "none", "pending_inputs": 0, "native_idle": True}


def double_card(sid: str, runtime: str, phase: str, *, owner=None, absence_proved=False, labels=None, identity=None,
                holds=None, close=None, decider=None, items=None, error=None, generation=None, native_id=None) -> dict:
    """The in-memory doubles' host writer (tests and budgets, never a production reading): one ``card/1`` whose
    ``session_card.phase`` is ``phase`` (``failed``: an attention card whose episode failed; ``attention``: one
    interrupted), its owner (``gone`` absent, ``unknown`` unknown), holds, close (the test's decider on it, when it
    types) and items as the test gave them. Native identity stays explicit; None remains unresumable."""
    import session_card
    process = ({"state": "absent", "absence_proved": bool(absence_proved)} if owner == "gone" else
               {"state": "unknown"} if owner == "unknown" else
               {"state": "starting"} if phase == "starting" else {"state": "alive", "ready": True})
    turn = {"state": {"running": "in_progress", "unknown": "unknown"}.get(phase, "idle"), "started_by": "input"}
    episode = ({"state": "open"} if phase == "running" else
               {"state": "closed", "outcome": {"attention": "interrupted", "failed": "failed"}.get(phase, "succeeded")})
    work = {**_DOUBLE_IDLE, **({"running": 1, "native_idle": False} if phase == "waiting" else {}),
            **({"recovery": True} if phase == "recovering" else {})}
    identity = identity if isinstance(identity, dict) else {}
    built = dict(id=sid, runtime=runtime, native_id=native_id, generation=generation if type(generation) is int else None,
                 lifetime_class=session_card.lifetime_class(labels, identity.get("role")),
                 identity={key: identity.get(key) for key in session_card.IDENTITY_KEYS},
                 labels=labels if isinstance(labels, dict) else {}, process=process, turn=turn, episode=episode,
                 work=work, schedule={"coverage": "complete"}, holds=holds or (), items=items or (),
                 faults=[{"code": "terminal_error", "detail": error}] if error else (),
                 forgotten={"at": None, "decider": session_card.decider("unknown")} if phase == "gone" else None,
                 store={"kind": "host_claude" if runtime == "claude" else "host_neon", "identity": None})
    closing = dict(close) if isinstance(close, dict) else {}
    if decider is not None:
        closing["decider"] = decider
    try:
        return session_card.card(close=closing, **built)
    except ValueError:                                  # a test's decider that does not type: no decider on the card
        return session_card.card(close={k: v for k, v in closing.items() if k != "decider"}, **built)


def _agy_card(eid: str) -> dict:
    """A fresh worker's stored card before its first write: running, owned, its writer live."""
    return {"id": eid, "execution_id": eid, "host_uuid": eid[4:] if eid.startswith("agy-") else eid,
            "backend": "antigravity", "native_session_id": None, "generation": 1,
            "version": 0, "agy_version": 0, "updated_at": None, "role": "worker", "agent": "quick-neon-xhigh",
            "model": "gemini-4-neon", "effort": "xhigh", "program": None, "socket": None, "parent": None,
            "labels": {}, "created": None, "recency": None, "last_input_uuid": None, "last_input_at": None,
            "owner": "owned", "durability": "verified", "state": "ready", "phase": "running",
            "delivery_attention": False, "occupied": True,
            "busy": True, "ready": True, "archived": False, "own_turn": "running", "fully_idle": False,
            "wake_pending": None, "tasks": {"coverage": "complete", "count": 0}, "pending_inputs": [],
            "delivery": {"complete": False, "required_incomplete": False, "observation_pending": False,
                         "hook_coverage_known": True, "incomplete_count": 0, "source": "stored host delivery report"},
            "terminal_error": None, "reasons": []}


class MemoryJournal:
    """The write journal as lines; the cursor is the index of the next line (``file:offset`` in production)."""

    def __init__(self, lines=()):
        self.lines = list(lines)

    def append(self, entry: dict) -> None:
        self.lines.append(entry)

    def end(self) -> str:
        return f"memory:{len(self.lines)}"

    def read(self, cursor: str):
        start = int(str(cursor or "").rpartition(":")[2] or 0)
        return [(f"memory:{i}", e) for i, e in enumerate(self.lines[start:], start)], f"memory:{len(self.lines)}"


class MemoryRecords:
    """Program roots (name, note, registry rows, children), sockets (title, note, created) and 📇 cards (the Library's
    card as ``ProgramCards.load`` returns it), by handle. ``reads`` counts Workflowy reads; a card is a local file."""

    def __init__(self):
        self.roots: dict[str, dict] = {}
        self.sockets: dict[str, dict] = {}
        self.cards: dict[str, dict] = {}
        self.seals: dict[str, dict] = {}     # the seal index's latest line by program (a reopen line included)
        self.reads = 0
        self.card_reads = 0

    def card(self, handle: str) -> dict | None:
        self.card_reads += 1
        found = self.cards.get(_handle(handle))
        if isinstance(found, Exception):
            raise found
        return found

    def seal(self, handle: str) -> dict | None:
        return self.seals.get(_handle(handle))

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


class MemoryHistory:
    """History's pruned sessions by program (``{handle: [{id, backend, kind, title, created, pruned_at}]}``)."""

    def __init__(self, pruned=None):
        self.rows = {_handle(h): list(rows) for h, rows in (pruned or {}).items()}
        self.archive: dict[str, dict] = {}   # by session id: {id, backend, program_core, archived_at, pruned_at} (ms)

    def pruned(self, handle: str) -> list[dict]:
        return list(self.rows.get(_handle(handle)) or [])

    def pruned_for_programs(self, handles) -> dict[str, list[dict]]:
        """The same batched History port as LibraryHistory, backed by deterministic in-memory rows."""
        return {handle: self.pruned(handle) for handle in dict.fromkeys(handles)}

    def program_members_summary(self, handles) -> dict[str, dict]:
        """Exact non-warm member sets, including archive facts which have not been pruned."""
        wanted = list(dict.fromkeys(handles))
        out = {handle: {"ids": set(), "first_created_at": None} for handle in wanted}
        for handle in wanted:
            records = [*self.pruned(handle), *(
                {"id": sid, **row, "created": float(row["created_at"]) / 1000.0
                 if row.get("created_at") is not None else None}
                for sid, row in self.archive.items() if _handle(row.get("program_core")) == _handle(handle))]
            for row in records:
                if not row.get("id") or row.get("kind") == "warm":
                    continue
                group = out[handle]
                group["ids"].add(row["id"])
                if row.get("created") is not None:
                    created = float(row["created"])
                    previous = group["first_created_at"]
                    group["first_created_at"] = created if previous is None else min(previous, created)
        return out

    def session(self, sid: str) -> dict | None:
        return self.archive.get(sid)

    def changes(self, since: float, limit: int) -> list[dict]:
        moved = [r for r in self.archive.values()
                 if float(r.get("archived_at") or 0) > since or float(r.get("pruned_at") or 0) > since]
        return sorted(moved, key=lambda r: max(float(r.get("archived_at") or 0), float(r.get("pruned_at") or 0)))[:limit]


# ------------------------------------------------------------------ production adapters (read-only, lazy imports)

# @beacon[
#   id=engine-meta@HostClaude,
#   slice_labels=opc-engine,opc-host-callers,
#   kind=ast,
#   comment=Read Claude catalog cards through one lazy host connection wrapper per Meta lifetime. Changes, a session by id and keyed inventory are stored-card questions (each card's card/1 is projected in Meta's row builder, P3 Y1I5DT E2.1); input recovery walks receipts and replay pages. No phase read and no native state observation here. Each IPC request opens its own socket; no polling loop lives in this adapter.,
# ]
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

    # @beacon[
    #   id=engine-meta@HostClaude.inputs,
    #   slice_labels=opc-engine,
    #   kind=ast,
    #   comment=Claude's every input between two passes (spec VXED27 §6, §30.2): the host's replay of the session's events lists each input's stdin_intent (its message uuid) from where no unseen one can precede it (the last seen input's own intent, or later: an event older than the card Meta last indexed, found back from the newest input in doubling steps); each one's receipt gives its send stamp. Accepts recognized schema-1 inputs-complete tick collection while enforcing one constant own-sid retention revision across every probe and page; an unclassified gap, unknown retention schema, whole forget, own-sid revision change mid-walk, or a walk past REPLAY_PAGES is the doubt rule: the newest alone, complete False.,
    # ]
    def inputs(self, sid: str, seen: str | None, newest: str | None, *, after=None) -> tuple[list[dict], bool]:
        """Every input taken after ``seen`` through ``newest``, oldest first, each with its send stamp. The host keeps
        one receipt per input (by its uuid; ``intent_cursor`` names its ``stdin_intent`` event) and lists the inputs
        only through its ``replay`` of the session's events. ``after``: the recency of the card Meta last indexed,
        which named ``seen`` as the newest input then, so every input since was taken after it (the walk's start).
        → (inputs, complete): complete is False when the inputs between could not be read (the doubt rule)."""
        call = self._host()
        try:
            head = call("receipt", execution_id=sid, message_uuid=newest) or None
        except Exception:  # noqa: BLE001 — its stamp unread: the cause is unknown
            return [{"id": newest, "stamp": None, "read": False}], True
        last = {"id": newest, "stamp": (head or {}).get("stamp"), "read": head is not None}
        if head is None:
            return [last], True                   # no receipt to walk from: the newest itself reads unknown
        try:
            between = _replayed(call, sid, seen, head, after)
        except Exception:  # noqa: BLE001 — a replay the host cannot give: the inputs between are in doubt
            between = None
        if between is None:
            return [last], False
        out = []
        for uid in between:
            try:
                receipt = call("receipt", execution_id=sid, message_uuid=uid) or None
            except Exception:  # noqa: BLE001 — listed, its stamp unread: its cause is unknown
                receipt = None
            out.append({"id": uid, "stamp": (receipt or {}).get("stamp"), "read": receipt is not None})
        return out + [last], True

    def session(self, sid: str) -> dict | None:
        from claude_headless.client import ask_session
        from claude_headless.errors import EXECUTION_NOT_FOUND, error_code
        try:
            answer = ask_session(self._host(), sid, fields="card")
        except Exception as error:  # noqa: BLE001
            if error_code(error) == EXECUTION_NOT_FOUND:
                return None
            raise
        return answer.get("row") if isinstance(answer, dict) and "row" in answer else answer

    def select(self, by: str, value: str) -> list[dict]:
        from claude_headless.client import ask_inventory
        from oc_claude_view import pages
        # every page of the host's inventory by one key, each card checked against the key it was asked by
        return [c for c in pages(ask_inventory, self._host(), by, value, fields="card") if _matches(c, by, value)]


def _durable(cursor) -> tuple[str, int]:
    """A host durable cursor ``identity:seq`` → (identity, seq); anything else is refused."""
    identity, _, seq = str(cursor or "").rpartition(":")
    if not identity or not seq.isdigit():
        raise ValueError(f"not a durable host cursor: {cursor!r}")
    return identity, int(seq)


_UNSET = object()


def _replay_complete(page: dict, domain: str) -> bool:
    """Frozen schema-1 replay-coverage predicate: no gap, or schema-1 retention with complete[domain] True."""
    if not isinstance(page, dict):
        return False
    if not page.get("gap"):
        return True
    ret = page.get("retention")
    return (isinstance(ret, dict) and ret.get("schema") == 1
            and isinstance(ret.get("complete"), dict)
            and ret["complete"].get(domain) is True)


def _replay_revision(page: dict) -> tuple[bool, int | None]:
    """(valid, own-sid working-store revision or None when retention is absent)."""
    ret = page.get("retention") if isinstance(page, dict) else None
    if ret is None:
        return True, None
    if isinstance(ret, dict) and ret.get("schema") == 1:
        rev = ret.get("revision")
        if type(rev) is int and rev >= 0:
            return True, rev
    return False, None


def _replayed(call, sid: str, seen: str | None, head: dict, after) -> list[str] | None:
    """The uuids of the inputs taken after ``seen`` and before ``head`` (the newest input's receipt), oldest first,
    read from the host's replay of this session's events (``stdin_intent``, ``intent_kind`` user; a permission or
    control answer is not an input); None when the walk passes REPLAY_PAGES, loses inputs coverage, or sees the
    session's own retention revision move mid-walk."""
    identity, top = _durable(head.get("intent_cursor"))
    floor = None
    if seen:
        try:
            floor = _durable((call("receipt", execution_id=sid, message_uuid=seen) or {}).get("intent_cursor"))[1]
        except Exception:  # noqa: BLE001 — no floor: the walk starts by the card's time alone, or at the start
            floor = None
    rev_state = [_UNSET]
    cursor = _walk_start(call, sid, identity, top, floor, after, rev_state=rev_state)
    found: list[str] = []
    for _ in range(REPLAY_PAGES):
        page = call("replay", execution_id=sid, cursor=cursor, limit=REPLAY_LIMIT) or {}
        if not _replay_complete(page, "inputs"):
            return None
        ok, rev = _replay_revision(page)
        if not ok:
            return None
        if rev_state[0] is _UNSET:
            rev_state[0] = rev
        elif rev != rev_state[0]:
            return None
        for event in page.get("events") or ():
            if _durable(event.get("cursor"))[1] >= top:
                return found[found.index(seen) + 1:] if seen in found else found
            detail = event.get("detail") or {}
            if (event.get("kind") == "stdin_intent" and detail.get("intent_kind") == "user"
                    and detail.get("message_uuid")):
                found.append(detail["message_uuid"])
        if not page.get("has_more"):
            raise ValueError("the replay ended before the newest input's own event")
        cursor = page.get("cursor")
    return None


def _walk_start(call, sid: str, identity: str, top: int, floor: int | None, after, *,
                rev_state: list | None = None) -> str | None:
    """Where the walk begins (a durable cursor; None is the session's first event): ``floor``, the last seen input's
    own intent, or later, the first point back from ``top`` in doubling steps whose next event of this session is
    older than ``after`` (less REPLAY_SLACK), so no unseen input precedes it."""
    if after is not None:
        step, edge = REPLAY_STEP, float(after) - REPLAY_SLACK
        while top - step > (floor or 0):
            at = top - step
            page = call("replay", execution_id=sid, cursor=f"{identity}:{at}", limit=1) or {}
            if not _replay_complete(page, "inputs"):
                raise ValueError("replay gap outside inputs coverage")
            ok, rev = _replay_revision(page)
            if not ok:
                raise ValueError("unknown replay retention metadata")
            if rev_state is not None:
                if rev_state[0] is _UNSET:
                    rev_state[0] = rev
                elif rev != rev_state[0]:
                    raise ValueError("session source revision changed during replay probe")
            first = (page.get("events") or [None])[0]
            if first is not None and _durable(first.get("cursor"))[1] < top and float(first.get("time") or 0) < edge:
                return f"{identity}:{at}"
            step *= 2
    return f"{identity}:{floor}" if floor is not None else None


# @beacon[
#   id=engine-meta@ServerOpenCode,
#   slice_labels=opc-engine,opc-host-callers,
#   kind=ast,
#   comment=Program Core's one OpenCode reader (E7O4O0 §2.5): session pages and the active set for Meta, an idle listed session's inbox (pending, CF-06), and each loaded location's shell registry on its own (shells_by_location: a failed location is named, the others stand). Keyed selection filters a full session listing; a session's card/1 is the card writer's one fresh observation (card: engine.meta.opencode.observe, P3 Y1I5DT E2.1). Input discovery walks recent user messages for changed tracked sessions; callers own the polling cadence.,
# ]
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

    def shells(self) -> dict[str, list[dict]]:
        from oc_client import oc_running_shells
        return oc_running_shells()

    def shells_by_location(self, *, timeout: float = 5.0) -> tuple[dict[str, list[dict]], set]:
        """Running shells by session, each loaded location's registry read on its own (§2.5 of [ap:E7O4O0]): → (owners,
        the locations whose read failed). The loaded-location list itself unread raises (every session unknown)."""
        from oc_client import oc_get, oc_running_shells
        loaded = oc_get("/api/debug/location", timeout=timeout)
        loaded = loaded.get("data", loaded) if isinstance(loaded, dict) else loaded
        if not isinstance(loaded, list):
            raise ValueError("unexpected loaded-location list")

        def get(path, timeout=timeout):   # the location list read once above; each registry read on its own
            return loaded if path == "/api/debug/location" else oc_get(path, timeout=timeout)
        owners, failed = {}, set()
        for directory in sorted({ref.get("directory") for ref in loaded if isinstance(ref, dict) and ref.get("directory")}):
            try:
                found = oc_running_shells(directories=[directory], timeout=timeout, get=get)
            except Exception:  # noqa: BLE001 — this location's sessions read unknown; the others stand
                failed.add(directory)
                continue
            for sid, items in found.items():
                owners.setdefault(sid, []).extend(items)
        return owners, failed

    def pending(self, sid: str) -> list[dict]:
        """The session's inbox: inputs accepted that no execution owns yet (CF-06 of [ap:BTDR9K]); raises unread."""
        from oc_client import oc_inbox
        return list(oc_inbox(sid) or [])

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

    # @beacon[
    #   id=engine-meta@ServerOpenCode.card,
    #   slice_labels=opc-engine,opc-program-core,opc-opencode-sessions,
    #   kind=ast,
    #   comment=Produce one fresh OpenCode card/1 via engine.meta.opencode.observe over lazy server reads (session record or 404 gone, active set, inbox, newest messages without full history, location shells with failed location reading unknown, and owned Switchboard watches), stored as facts.card1 on Meta.step and returned on fresh reads.,
    # ]
    def card(self, sid: str, *, session: dict | None = None, active=None, shells: dict | None = None,
             failed=(), watched=None, now: float | None = None) -> dict | None:
        """One fresh observation of ``sid`` → its ``card/1`` (``opencode.observe``'s). ``session``: its record as
        listed (None: read now; a 404 is gone); ``active``: the active set read this pass (None: read now);
        ``shells``/``failed``: the pass's shared location reads (``shells_by_location``; None: its own location read
        now); ``watched``: a callable counting the Switchboard watches it owns."""
        from oc_client import OpenCodeError, oc_get, oc_inbox, oc_recent_messages, oc_running_shells
        from .opencode import observe
        if session is None:
            session = self.session(sid)
        if active is None:
            active = self.active()

        def own_shells():
            location = (session or {}).get("location")
            directory = location.get("directory") if isinstance(location, dict) else None
            if shells is not None:
                if directory in set(failed or ()):
                    raise OpenCodeError(503, "location", "its location's shell registry could not be read")
                return list(shells.get(sid) or [])
            return oc_running_shells(directories=[directory], timeout=10, get=oc_get).get(sid, []) if directory else []
        return observe(session, active=sid in set(active or ()), inbox=lambda: oc_inbox(sid),
                       messages=lambda: list(reversed(oc_recent_messages(sid, RECENT_MESSAGES) or [])),
                       shells=own_shells, watched=watched, now=now, sid=sid).card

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


# @beacon[
#   id=engine-meta@HostAntigravity,
#   slice_labels=opc-engine,opc-host-callers,
#   kind=ast,
#   comment=Read stored Antigravity cards and input boundaries through one lazy connection wrapper per Meta lifetime: changes is paged by the feed reader, select answers keyed membership, and inputs reads stored receipts; select and inputs follow the host's pages through oc_agy.pages (one request against a host that answers whole). Session is an exact-id select; each row's card/1 is projected in Meta's row builder (from_neon_body, P3 Y1I5DT E2.1), never observed. Missing feed capability is rechecked through health and reported as not offered; each IPC request still opens its own socket.,
# ]
class HostAntigravity:
    """The live host's stored Antigravity cards (one connection per Meta, as ``HostClaude``); ``host``: a connection
    to read through instead (tests: ``MemoryAntigravity``)."""

    def __init__(self, host=None):
        self._conn = host

    def _host(self):
        if self._conn is None:
            import oc_backend
            self._conn = oc_backend.connect(require_seats=False, wait=False)
        if (self._conn.health or {}).get("antigravity_feed") != 1:
            self._conn.call("health", wait=False)      # read again: a host restarted since may advertise it now
            if (self._conn.health or {}).get("antigravity_feed") != 1:
                raise FeedUnsupported(AGY_ABSENT)
        return self._conn

    def _call(self, operation: str, **params):
        return self._host().call("antigravity", operation=operation, wait=False, **params)

    def changes(self, since: int, limit: int) -> dict:
        page = self._call("changes", since=int(since), limit=int(limit))
        if not isinstance(page, dict) or not isinstance(page.get("rows"), list):
            raise ValueError("the host's Antigravity changes page is malformed")
        return page

    def inputs(self, sid: str, seen: str | None, newest: str | None, *, after=None) -> tuple[list[dict], bool]:
        """The inputs after ``seen`` through ``newest`` from their stored receipts, oldest first, each with its send
        stamp (read: its receipt was read), every page of the interval (``oc_agy.pages``; Meta's ``after``, a
        recency, is never the host's page cursor); a boundary the host does not hold is the doubt rule: the newest,
        unread."""
        import oc_agy
        listed = []
        for got in oc_agy.pages(lambda **cursor: self._call("inputs", execution_id=sid, seen=seen, newest=newest,
                                                            **cursor)):
            page = got.get("inputs") if isinstance(got, dict) else None
            if not isinstance(page, list) or got.get("complete") is not True:
                return ([{"id": newest, "stamp": None, "read": False}] if newest else []), False
            listed.extend(page)
        return [{"id": i.get("id"), "stamp": i.get("stamp"), "read": True, "consumed": i.get("consumed")}
                for i in listed if isinstance(i, dict)], True

    def session(self, sid: str) -> dict | None:
        rows = self.select("execution_id", sid)
        return rows[0] if rows else None

    def select(self, by: str, value: str) -> list[dict]:
        import oc_agy
        rows = []
        for got in oc_agy.pages(lambda **cursor: self._call("select", by=by, value=value, **cursor)):
            page = got.get("rows") if isinstance(got, dict) else None
            if not isinstance(page, list):
                raise ValueError("the host's Antigravity select answer is malformed")
            rows.extend(page)
        return [r for r in rows if isinstance(r, dict) and _matches(r, by, value)]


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


def raw_mirror_rows(note: str | None) -> list[dict]:
    """The raw root ``program_interface.sessions`` rows as the mirror holds them, with no registry reader or archive walk."""
    from oc_view import extract_yaml_block
    interface = (extract_yaml_block(note or "", "program_interface") or {}).get("program_interface")
    rows = interface.get("sessions") if isinstance(interface, dict) else None
    return [dict(row) for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


# @beacon[
#   id=engine-meta@WorkflowyRecords,
#   slice_labels=opc-program-core,
#   kind=ast,
#   comment=Adapt authored Workflowy records and cached cards while sharing a supplied read-only Store for every card and seal lookup, including single-program shape and Boom joins; no nested engine reader. Listings still accept an explicit snapshot Store. Typed not_found and unread source semantics, lightweight clients and the loop-safe daemon bridge remain unchanged.,

# ]
class WorkflowyRecords:
    """A program's records through the Workflowy client (reads only: ``node.read``, the raw root mirror, a
    headings-only child listing), and its 📇 card from the Library's local file."""

    _cards = None

    def __init__(self, *, store=None):
        self.store = store
        self._cards = None

    def card(self, handle: str) -> dict | None:
        """The program's 📇 card as every reader sees it (``program_cards.ProgramCards().load``: the Library's local
        file, mtime-cached; it never touches Workflowy)."""
        if self._cards is None:
            from program_cards import ProgramCards
            self._cards = ProgramCards()
        return self._cards.load(handle, store=self.store)

    def seal(self, handle: str, *, store=None) -> dict | None:
        """The program's seal record in the engine store (``oc_seal_ledger.get``: one O(1) primary-key query, never
        all of them; a reopen kept and no Workflowy read); None when it has none, and ProgNotMigrated before the
        cutover gate is set."""
        import oc_seal_ledger
        return oc_seal_ledger.get(_core(handle), store=store if store is not None else self.store)

    def seals(self, handles=None, *, store=None) -> dict[str, dict]:
        """Latest seal records in one scoped query, sharing the listing's connection and WAL snapshot."""
        import oc_seal_ledger
        return oc_seal_ledger.latest(handles=handles, store=store if store is not None else self.store)


    def _run(self, work):
        """One read in an event loop of its own: ``asyncio.run`` here when no loop is running, else the same
        ``asyncio.run(go())`` on a dedicated ``daemon=True`` thread (never a ``ThreadPoolExecutor``, whose
        ``atexit`` join can hang) with the exact value or exception carried back to the caller."""
        import asyncio
        import threading
        from oc_common import Workflowy

        async def go():
            async with Workflowy(lightweight=True) as wf:
                return await work(wf)

        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(go())
        outcome = {}

        def bridge():
            try:
                outcome["value"] = asyncio.run(go())
            except BaseException as error:  # noqa: BLE001 — the caller sees the exact read failure
                outcome["error"] = error

        worker = threading.Thread(target=bridge, name="workflowy-records", daemon=True)
        worker.start()
        worker.join()
        if "error" in outcome:
            raise outcome["error"]
        return outcome.get("value")

    def root(self, handle: str, *, missing_only: bool = False) -> dict | None:
        """One authored note. Socket intake requests ``missing_only`` so an error is never mistaken for absence."""
        from workflowy_invocation import WorkflowyUnreachable, tool_error

        async def work(wf):
            import json
            text = await wf.read_note_text(handle)
            error = tool_error(text)
            if error:
                if missing_only and error.get("code") != "not_found":
                    raise RuntimeError(f"{error.get('code') or 'operation_failed'}: "
                                       f"{error.get('message') or 'the socket could not be read'}")
                return None
            first, _, note = text.partition("\n")
            uuid = None
            try:   # the node's UUID, which the write journal names (node.resolve: a read)
                uuid = (json.loads(await wf.call("node", "resolve", {"node_handle": handle})) or {}).get("uuid")
            except WorkflowyUnreachable:   # the keeper's deadline: no answer, so no root read at all this pass
                raise
            except Exception:  # noqa: BLE001 — unresolved: its journal lines are not matched until it is
                uuid = None
            return {"name": first, "note": note, "id": uuid}
        return self._run(work)

    def registry(self, handle: str, note: str | None = None) -> list[dict]:
        """The root's raw ``program_interface.sessions`` rows: the authored mirror, parsed as written.

        Reads only the root note when ``note`` is not supplied and never imports ``oc_registry`` or walks archives.
        """
        if note is None:
            async def work(wf):
                return (await wf.read_note(handle))[1]
            note = self._run(work)
        return raw_mirror_rows(note)

    def children(self, handle: str) -> list[dict]:
        """The root's direct children as the port names them (``id``, like ``root``): the cache listing calls a node's
        UUID ``uuid``, and a leg indexed without its node is never matched by a write, so never read again."""
        from oc_common import cached_children

        async def work(wf):
            return [{**row, "id": row.get("uuid")} for row in (await cached_children(wf, handle))[1]]
        return self._run(work)

    def socket(self, handle: str) -> dict | None:
        """A definitive missing node, a readable note, or an exception for an unreadable source."""
        return self.root(handle, missing_only=True)


# @beacon[
#   id=engine-meta@LibraryHistory,
#   slice_labels=opc-engine,opc-history,
#   kind=ast,
#   comment=Read-only History adapter for pruned members, exact batched program reach, one session and capture or prune changes. Each batched read opens archive.sqlite3 once and chunks program scopes at 500; reach includes unpruned retained members and excludes warm bases. Missing or unreadable archives raise so Room reports honest coverage.,
# ]
class LibraryHistory:
    """History's archive in the Manager Library (``oc_history``, opened read-only, never migrated)."""

    def pruned(self, handle: str) -> list[dict]:
        """One program's pruned members through the same batched archive reader."""
        return self.pruned_for_programs([handle]).get(handle, [])

    # @beacon[
    #   id=engine-meta@LibraryHistory.pruned_for_programs,
    #   slice_labels=opc-engine,opc-history,opc-room-api,
    #   kind=ast,
    #   comment=Read all requested programs' pruned session metadata in 500-handle chunks on one read-only archive connection; return grouped canonical handles with seconds-based clocks and no source writes.,
    # ]
    def pruned_for_programs(self, handles) -> dict[str, list[dict]]:
        """Pruned members of a cohort, using one archive open rather than one open per program."""
        import oc_history
        import oc_history_settings
        wanted = list(dict.fromkeys(handles))
        out = {handle: [] for handle in wanted}
        if not wanted:
            return out
        cores = {_core(handle): handle for handle in wanted}
        con = oc_history.open_archive(oc_history_settings.load().archive_path, readonly=True)
        if con is None:
            raise FileNotFoundError("History's archive is absent")
        try:
            names = list(cores)
            for at in range(0, len(names), 500):
                chunk = names[at:at + 500]
                rows = con.execute(
                    "SELECT program_core, id, backend, kind, title, created_at, pruned_at FROM sessions WHERE "
                    "program_core IN (" + ",".join("?" * len(chunk)) + ") "
                    "AND pruned_at IS NOT NULL AND id IS NOT NULL", chunk).fetchall()
                for r in rows:
                    out[cores[r[0]]].append(
                        {"id": r[1], "backend": r[2], "kind": r[3], "title": r[4],
                         "created": (r[5] or 0) / 1000 or None, "pruned_at": (r[6] or 0) / 1000 or None})
        finally:
            con.close()
        return out

    # @beacon[
    #   id=engine-meta@LibraryHistory.program_members_summary,
    #   slice_labels=opc-engine,opc-history,opc-room-api,
    #   kind=ast,
    #   comment=Read exact non-warm archive member ID sets and earliest birth times for a program cohort on one read-only archive connection; include unpruned rows so live index retention never undercounts reach.,
    # ]
    def program_members_summary(self, handles) -> dict[str, dict]:
        """Exact archive identities for union with live members, never an additive count approximation."""
        import oc_history
        import oc_history_settings
        wanted = list(dict.fromkeys(handles))
        out = {handle: {"ids": set(), "first_created_at": None} for handle in wanted}
        if not wanted:
            return out
        cores = {_core(handle): handle for handle in wanted}
        con = oc_history.open_archive(oc_history_settings.load().archive_path, readonly=True)
        if con is None:
            raise FileNotFoundError("History's archive is absent")
        try:
            names = list(cores)
            for at in range(0, len(names), 500):
                chunk = names[at:at + 500]
                rows = con.execute(
                    "SELECT program_core, id, created_at FROM sessions WHERE program_core IN ("
                    + ",".join("?" * len(chunk)) + ") AND id IS NOT NULL AND COALESCE(kind, '') != 'warm'",
                    chunk).fetchall()
                for core, sid, created_ms in rows:
                    group = out[cores[core]]
                    group["ids"].add(sid)
                    if created_ms is not None:
                        created = float(created_ms) / 1000.0
                        previous = group["first_created_at"]
                        group["first_created_at"] = created if previous is None else min(previous, created)
        finally:
            con.close()
        return out

    _FACTS = "SELECT id, backend, program_core, archived_at, pruned_at, archive_version FROM sessions"

    def _query(self, sql: str, args) -> list[dict]:
        import oc_history
        import oc_history_settings
        con = oc_history.open_archive(oc_history_settings.load().archive_path, readonly=True)
        if con is None:
            raise FileNotFoundError("History's archive is absent")
        try:
            rows = con.execute(sql, args).fetchall()
        finally:
            con.close()
        keys = ("id", "backend", "program_core", "archived_at", "pruned_at", "archive_version")
        return [dict(zip(keys, r)) for r in rows]

    def session(self, sid: str) -> dict | None:
        """History's record of one session (its newest capture, ms; ``pruned_at`` when History pruned it), or None."""
        rows = self._query(self._FACTS + " WHERE id=? ORDER BY archived_at DESC LIMIT 1", (sid,))
        return rows[0] if rows else None

    def changes(self, since: float, limit: int) -> list[dict]:
        """Sessions captured or pruned after ``since`` (ms), oldest first, at most ``limit`` (§3.3's History facts)."""
        return self._query(self._FACTS + " WHERE id IS NOT NULL AND (archived_at > ? OR pruned_at > ?) ORDER BY "
                           "max(archived_at, coalesce(pruned_at, 0)) LIMIT ?", (since, since, int(limit)))


# @beacon[
#   id=engine-meta@HostHolds,
#   slice_labels=opc-program-core,opc-host-callers,
#   kind=ast,
#   comment=Named seat_turn router seam for Meta.admit_holds: forwards hold and release to the session owner and reads advertised host capabilities from one health answer (cached once per pass while hold is listed, at most once a minute while unlisted or unreachable). Imports only those named operations; never decides or closes sessions.,
# ]
class HostHolds:
    """The hold step's owner verbs (P3 [ap:Y1I5DT] E1.5), through ``seat_turn``'s routers: ``advertised(backend)``
    reads the host's lists (``health.implemented``, ``antigravity_operations``) from one health answer, and ``hold`` /
    ``release`` ask the owner. Nothing here decides; ``Meta.admit_holds`` does. While no list carries ``hold`` (or no
    host answers), the answer is kept a minute (``UNLISTED_SECONDS``, [ap:TELNDI] 4): the step is inert then, and a
    host's new ``hold`` is seen within a minute and a pass."""

    LIST_SECONDS = 2.0       # one health answer serves both backends' checks within a pass
    UNLISTED_SECONDS = 60.0  # while neither list carries hold: the host's lists read at most once a minute

    def __init__(self, clock=time.monotonic):
        self._health, self._at, self._clock = None, 0.0, clock

    def advertised(self, backend: str) -> bool:
        from seat_turn import _advertised, _connect
        listed = self._health is not None and any(
            _advertised(b, type("Listed", (), {"health": self._health})()) for b in ("claude", "antigravity"))
        keep = self.LIST_SECONDS if listed else self.UNLISTED_SECONDS
        if self._health is None or self._clock() - self._at > keep:
            try:
                host = _connect("claude")
            except Exception:  # noqa: BLE001 — no host: nothing is advertised
                self._health, self._at = {}, self._clock()
                return False
            self._health, self._at = dict(getattr(host, "health", None) or {}), self._clock()
        return _advertised(backend, type("Listed", (), {"health": self._health})())

    def hold(self, session: str, cls: str, ref: str) -> dict:
        from seat_turn import hold
        return hold(session, cls, ref)

    def release(self, session: str, ref: str, told: dict) -> dict:
        from seat_turn import release
        return release(session, ref, told)


class SeatBaseMap:
    """The seat-base map ``packages/seatbases.json`` through its one reader, ``oc_seat.read_map`` (P3 E1.4): a flat
    ``{handle: session}`` map; a malformed file raises (SystemExit), which the step reads as unreadable."""

    def read(self) -> dict:
        from oc_seat import read_map
        return read_map()


def production(*, store=None) -> dict:
    """The live adapters: {claude, opencode, antigravity, journal, records, history, holds, seatbases}."""
    return {"claude": HostClaude(), "opencode": ServerOpenCode(), "antigravity": HostAntigravity(),
            "journal": LibraryJournal(), "records": WorkflowyRecords(store=store), "history": LibraryHistory(),
            "holds": HostHolds(), "seatbases": SeatBaseMap()}


def _core(value) -> str | None:
    import re
    m = re.search(r"\[?ap:([A-Za-z0-9]+)\]?", str(value or ""))
    return m.group(1).upper() if m else (str(value).strip() or None) if value else None


def _handle(value) -> str:
    core = _core(value)
    return f"[ap:{core}]" if core and len(core) <= 8 and core.isalnum() else str(value)
