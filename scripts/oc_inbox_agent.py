#!/usr/bin/env python3
"""oc.sh inbox_agent: Dan's inbox agent (Inbox-001, -002, …): one cheap standing session that takes the programs'
messages to the Manager, settles bookkeeping itself and batches everything else to the primary.

    oc.sh inbox_agent status [--json] [--no-host]     covering · starting · overdue · stopped (exit 0 · 3 · 4 · 5)
    oc.sh inbox_agent start [--page "[ap:P]"] [--model grok|kimi|gpt | --agent quick-…] [--successor-of ID]
                                                       one release's shim for `oc.sh standing hand-over inbox`
    oc.sh inbox_agent stop --session ID                the shim for `oc.sh standing stop inbox` (the holder only)
    oc.sh inbox_agent beat [--session ID]              whether this session holds the inbox (it adopts no one:
                                                       `oc.sh standing hand-over inbox --to SESSION` does)
  Who holds the inbox, its number and its queue (items, batches, the 📥N and B-number counters, the batch window)
  are the role's, in the engine's store (scripts/engine/seats, spec [ap:D0GOY0]); only a handover changes the holder,
  and a retired holder's verbs below are refused (`You are retired: Inbox-037 holds the inbox; end your turn.`).
  The inbox's own verbs (run from its session). Its words go in a file it writes first (F, and R for a recommendation),
  never inside the command's quotes: the shell expands $ inside double quotes ($0.19 arrived as /bin/bash.19), and an
  apostrophe ends single quotes. Use a file or a quoted heredoc for long prose or $, backticks and quotes;
  short uncomplicated phrases may still use --text or --recommends. Every file flag accepts - for stdin.
    oc.sh inbox_agent hold N --text-file F [--recommends-file R] [--urgent]
                                                       item N into the next batch: F what it asks, R what its
                                                       sender recommends, if it said
    oc.sh inbox_agent done N [--note-file F]           item N settled with no reply and no batch
    oc.sh inbox_agent reply N --file F                 its own bookkeeping answer to item N's sender
    oc.sh inbox_agent finding KEY --text-file F [--program "[ap:P]"] [--recommends-file R] [--urgent] [--again | --known]
                                                       its hourly check-in's finding, held for the batch once per KEY
                                                       (it is the watch while no #mgr-watch page is open: the
                                                       keeper wakes its check-in; oc.sh standing done watch
                                                       check-in ends it, [ap:Z08PJ3])
    oc.sh inbox_agent rule N --file F                  its own ruling on a halt the halt bar clearly answers:
                                                       `Inbox-NNN rules, under [ap:9YT8P2]:` (Dan's standing permission)
    oc.sh inbox_agent tick [--now]                     a by-hand pass of the role's batch duty (the keeper runs it every
                                                       pass): compose at the window's due time (--now: at once), send it
                                                       to the primary once its turn is closed, read the reply, fan out
  Watches (the engine's, for the Manager on duty: every Conductor start registers its program; by hand too):
    oc.sh inbox_agent watch (SESSION | "[ap:PROG]") [--program "[ap:PROG]"] [--by WHO]
    oc.sh inbox_agent unwatch (SESSION | "[ap:PROG]")  oc.sh inbox_agent watches [--all] [--json]
  Reading (anyone):
    oc.sh inbox_agent log [--since 6h] [--limit 50 | --all] [-v] [--json] [--publish] [--batch B0141]
                                                       recent inbox activity and watch outcomes (in · held · done ·
                                                       replied · ruled · desk · batched · relayed · rang · rested);
                                                       -v adds low-level engine journal lines; --batch prints one
                                                       batch whole: text, sent, answered, relays
    oc.sh inbox_agent queue                            the open items: what the next batch carries

While it covers (or is starting), a program's `oc.sh steer --manager` (bare or naming the current primary by number)
and the allocator's notices reach it instead of the primary; each message arrives tagged 📥N. What reaches Dan at once,
in the batch or only in the log is one table, config/delivery.toml (engine.seats.policy, spec §17, Dan's ruling
[ap:5SZ1TM]; `oc.sh standing delivery` prints it): a notice it sends at once (the tripwire, the allocator's money and
runaway kinds) and a message opening MESSAGE FOR DAN or `RTM question · halt` go straight to the primary from the
sender; `hold` applies the table to every item (a held message of a program Dan waits on, or a critical one, goes at
once, to the Desk first: its question reaches the Desk before Dan) and records the deciding kind on it; the batch window
is the table's, 15 minutes, always. Every item needs a disposition
(hold, done, reply) within 20 minutes, and a due batch must go out within 10 minutes of its time, or the inbox reads
overdue and messages fall back to the primary as before. The primary answers a batch in its own chat, one line per
item (`B0007.2 → [ap:PROG]: …`, `B0007.3 → allocator: …`, `B0007.4 (noted)`, `B0007 (hold)`); the batch duty
(engine.seats.batch) reads that reply from the primary's conversation and sends each line, verbatim, under the
primary's own label with "via Inbox-NNN": a standing role's to its holder now, a program's through oc_steer. A reply
with no such line is asked about once, never guessed. Every program the Manager launches is watched by the
engine's keeper for the Manager on duty (engine.switchboard.watches, spec §15): a turn end rings only when the
program's facts changed (a new Result, heading or Owed entry, a HALT, a PARTIAL, a question, a death), after Dan's or a
Manager's word with nothing changed and no background wait (once), or in doubt; a relay, an `oc.sh ask` or a resume
that changed nothing is journalled, never rung. A ring is this module's `ring`, its class the delivery table's for its
event and program, its own kind recorded beside it: at once, an urgent item the keeper sends to the primary on its
next pass (a question ring is offered to the Desk first); batch, held for the batch
(a HALT also nudges the inbox while it covers); log only, journalled. A fork's doorbell waiting for its quick program's
end claims that stop (claim): ring writes it `claimed` (never batched), the doorbell takes it (`delivering`) and
prints it with the fork's report, and the stop is settled done only on a Manager-side receipt, that call's own notice
in the Manager's conversation (settle_claims, oc_call_receipt); a claimant gone first, or a notice that cannot reach
the Manager, leaves the stop to the batch. The queue (with the published log pages, as findings) and the watches live
in the engine's store; the history in the engine's journal (engine_events) and, read-only when it exists, a
pre-cutover inbox-agent/log.jsonl. Design: [ap:4URETJ]; build [ap:257TAC]; the
standing seats core [ap:D0GOY0].
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import hashlib
import io
import json
import os
import re
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from types import MappingProxyType

sys.path.insert(0, str(Path(__file__).resolve().parent))

STATE_DIR = (Path(os.environ.get("XDG_STATE_HOME") or (Path.home() / ".local/state"))
             / "opencode-companion" / "inbox-agent")
STARTING_GRACE = 30 * 60    # a started session has this long to settle its first item or beat
OVERDUE_AFTER = 10 * 60     # a due batch not sent (or a sent one not being collected) this long after its time
HANDLE_WITHIN = 20 * 60     # every delivered item gets a disposition within this long
KEEP_DAYS = 7               # settled items and finished batches leave the role's queue after this (the log keeps them)
EXIT = {"covering": 0, "starting": 3, "overdue": 4, "stopped": 5}
MODELS = {"grok": "quick-grok47sub-high", "kimi": "quick-kimi31-max", "gpt": "quick-sol61-xhigh"}
AGENT = MODELS["grok"]
ROW = "MGR_TOOL.inbox"
TARGET = "0.3"
OC_SH = Path(__file__).resolve().parent / "oc.sh"
TOKEN = "📥"
OPEN = ("new", "held", "urgent")   # an item still owed something: a disposition, or an answer from the primary
CLAIMED, DELIVERING = "claimed", "delivering"   # a stop held for a fork's doorbell; taken by it, awaiting receipt
FOR_CALL = (CLAIMED, DELIVERING)   # outside OPEN, so no batch (and no older inbox code) ever takes one
RECEIPT_WAIT = 2 * 3600.0   # a delivery still pending or unreadable this long after its call ended rides the batch
ROLE = "inbox"                     # the standing role this agent holds (config/standing_roles.toml)
QUEUE_KEYS = ("items", "batches", "next_item", "next_batch", "findings", "window")   # the role's queue, in the store
PUBLISHED = "📜 "                   # a findings key `📜 YYYY-MM-DD`: that day's published log pages {page: handle}
FAILED_EVENTS = ("unanswered", "unsent", "asked-again", "primary-unread", "conductor.gone",
                 "seat.halted", "seat.gone", "seat.failed", "seat.stalled")   # log lines that name a failure
DIGEST_FAILURES = 30               # failure lines the day's digest page carries; the rest stay in the journal

from engine.seats.batch import ARROW, REPLY_LINE, ap_core, compose_batch, parse_reply  # noqa: E402 — the batch's formats
from engine.seats.batch import _desk_first  # noqa: E402 — the batch's one rule for what the Desk is offered first
from engine.meta.rules import HUMAN_POINTER as _HUMAN_POINTER  # noqa: E402 — Meta's one pointer rule (R7)
from engine.seats.batch import reply_target as route_of  # noqa: E402,F401 — the item's reply address


def iso(ts) -> str | None:
    return None if ts is None else datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def hhmm(ts) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%H:%M")


def duration(text: str) -> float:
    """'15m', '1h', '1h30m', '90s' or bare minutes → seconds (the allocator agent's own reader)."""
    from oc_allocator_agent import duration as read
    return read(text)


# ----------------------------------------------------------------------------- state and log

def _dir(state_dir) -> Path:
    return STATE_DIR if state_dir is None else Path(state_dir)


_SEATS: dict = {}
_SEATS_LOCK = threading.Lock()


def seats():
    """Seats on the engine's store: one per store path in this process, made once (under a lock) and shared by every
    thread. A steer reads the inbox on an executor thread (oc_managers.manager_state's asyncio.to_thread) and admits on
    the event loop's (oc_steer.run_inbox); the Store's one lock lets either use a store the other opened."""
    from engine.seats import Seats
    from engine.store import default_path
    key = str(default_path())
    with _SEATS_LOCK:
        if key not in _SEATS:
            s = Seats.open()
            # W2-B P8: the shared Seats carries the live mailbox its migrated senders ask for (the batch duty this
            # module ticks runs through batch.advance). Built lazily as the keeper builds it, with the Desk and Seats
            # mirrors read at run time (A1), and never flipping the cutover row: every migrated sender still fails
            # closed (exit 75) until W2-C.
            from engine import desk as engine_desk
            from engine.msg import Mail
            from engine.seats import batch as seats_batch
            from engine.seats import queue as seats_queue
            Mail.ensure(s.store)
            seats_queue.ensure(s.store)
            s.mail = Mail(s.store, s, door=s.door,
                          desk_mirror=getattr(engine_desk, "mirror_mail", None),
                          return_mirror=getattr(seats_batch, "on_mail_returned", None),
                          seats_mirror=seats_queue.on_mail_settled)
            _SEATS[key] = s
        return _SEATS[key]


def _frozen(value):
    """A read-only copy (dicts → mappingproxy, lists → tuple): a write to it raises, never drops silently."""
    if isinstance(value, dict):
        return MappingProxyType({k: _frozen(v) for k, v in value.items()})
    if isinstance(value, list):
        return tuple(_frozen(v) for v in value)
    return value


def _view(doc: dict, s) -> dict:
    """The role's queue document plus the engine's live watches by key. The watches are read-only, to any depth (a
    write raises TypeError or AttributeError): a watch is written through this module's watch verbs or
    engine.switchboard.watches.update, never through the queue's transaction."""
    from engine.switchboard import watches
    return {**{k: doc[k] for k in QUEUE_KEYS}, "watches": _frozen({w["key"]: w for w in watches.live(s.store)
                                                                    if watches.on_duty(w)})}


def load(state_dir=None) -> dict:
    """The inbox's state as its verbs read it: the role's queue (items, batches, counters, findings, window) and the
    engine's live watches, both from the store. Who holds the inbox is never part of it: ``seats().holder("inbox")``."""
    from engine.seats import queue
    s = seats()
    return _view(queue.read(s.store, ROLE), s)


@contextlib.contextmanager
def transaction(state_dir=None):
    """One read-modify-write of the role's queue: one store transaction (BEGIN IMMEDIATE, so writers across processes
    queue), written on a clean exit only. Its `watches` are read-only: a write to one raises (see _view)."""
    from engine.seats import queue
    from engine.switchboard import watches
    s = seats()
    watches.ensure(s.store)   # its schema step is a write of its own: never inside the queue's transaction
    with queue.edit(s.store, ROLE) as doc:
        state = _view(doc, s)
        yield state
        for k in QUEUE_KEYS:
            doc[k] = state.get(k) if k != "window" else (state.get("window") or None)


def _write_inbox_event(store, entry: dict) -> None:
    """One inbox event into the engine's journal (engine_events), whole, as the row's own writer.

    The journal's closed kind list (engine.store.EVENT_KINDS) has no inbox kind yet, and the prefix rule lets one
    module write engine_events: "engine" — so the row is written as that module, its kind prefixed ``inbox.`` and the
    entry itself in its body, and ``read_log`` projects it back to exactly the entry it was given.
    """
    event = str(entry.get("event") or "?")
    with store.write("engine") as tx:
        tx.execute(
            "INSERT INTO engine_events(at, kind, module, program, session, subject, body) VALUES (?,?,?,?,?,?,?)",
            (float(entry.get("at") or 0), f"inbox.{event}", "engine",
             entry.get("program"), entry.get("session") or entry.get("to") or entry.get("target"),
             str(entry.get("batch") or entry.get("n") or event),
             json.dumps({"entry": entry}, ensure_ascii=False, sort_keys=True)),
        )


def log_event(event: str, *, state_dir=None, now=None, **fields) -> dict:
    """Record one inbox event in the engine's journal (engine_events): what came in, what became of it, what went out.

    No file is ever created, opened, locked or appended to; a store that is not built yet loses the line, never the
    inbox's behavior."""
    entry = {"at": time.time() if now is None else now, "event": event, **fields}
    try:
        _write_inbox_event(seats().store, entry)
    except Exception:  # noqa: BLE001 — a store not yet built has no journal; no file is touched either way
        pass
    return entry


# @beacon[
#   id=oc-inbox-agent@read_log,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=The inbox's raw history, read together (spec §26.3): the engine's journal (engine_events) — the inbox's own events, and every engine journal row when journal=True — plus the live Mail returns (msg_messages), merged by time; journal=False reads the inbox's own events alone, never the engine's journal. A pre-cutover inbox-agent/log.jsonl, when it is already on disk, is read read-only and is never created, rewritten or appended to. `oc.sh inbox_agent log` filters and caps it via render_log (default --since 6h --limit 50, dropping RECORD_ONLY and return_clock heartbeats; -v adds low-level engine journal lines); `--batch B0141` prints one batch whole.,
# ]
def read_log(state_dir=None, since: float | None = None, *, journal: bool = True) -> list[dict]:
    """The inbox's history: its own events from the engine's journal, the engine's journal rows when ``journal``, and
    the live Mail returns; a pre-cutover ``log.jsonl`` already on disk is read read-only and never created."""
    out = []
    path = _dir(state_dir) / "log.jsonl"
    if path.is_file():   # read-only history: a file that is already there, never one this code makes
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            lines = []
        for line in lines:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if isinstance(entry, dict) and (since is None or (entry.get("at") or 0) >= since):
                out.append(entry)
    try:
        rows = seats().store.events(since=since)
    except Exception:  # noqa: BLE001 — a store not yet built has no journal; the historical file still reads
        rows = []
    mail_facts: set = set()   # (subject, state) and (subject, kind) the journal already carries for a Mail message
    for e in rows:
        kind = str(e.get("kind") or "")
        if kind.startswith("inbox."):
            entry = e.get("entry")
            if isinstance(entry, dict):
                out.append({**entry, "at": entry.get("at") or e.get("at"), "event": kind[6:]})
            continue
        subject, state = e.get("subject"), e.get("state")
        if isinstance(subject, str) and subject.startswith("M-"):
            mail_facts.add((subject, state if isinstance(state, str) else ""))
            mail_facts.add((subject, kind))
        if journal:
            out.append({**{k: v for k, v in e.items() if k not in ("kind", "session", "subject", "id")},
                        "event": kind, "target": e.get("session"), "key": e.get("subject"), "journal": True})
    if journal:
        try:
            store = seats().store
        except Exception:  # noqa: BLE001 — a store not yet built has no mailbox tables to merge
            store = None
        if store is not None:
            try:
                names = {row["name"] for row in store.read("SELECT name FROM sqlite_master WHERE type='table'")}
                if "msg_messages" in names:
                    sql = ("SELECT id, key, kind, state, program, recipient, delivered_to, created_at, settled_at, why "
                           "FROM msg_messages WHERE state IN ('returned', 'uncertain', 'held')")
                    args: tuple = ()
                    if since is not None:
                        sql += " AND COALESCE(settled_at, created_at) >= ?"
                        args = (since,)
                    for row in store.read(sql + " ORDER BY id", args):
                        mid, state = int(row["id"]), str(row["state"] or "")
                        key = f"M-{mid}"
                        if (key, state) in mail_facts or (key, f"mail.{state}") in mail_facts:
                            continue   # the journal already tells this message's story
                        why = " ".join(str(row["why"] or "").split())
                        out.append({"at": row["settled_at"] or row["created_at"], "event": f"mail.{state}", "key": key,
                                    "target": row["delivered_to"] or row["recipient"], "program": row["program"],
                                    "summary": f"{key} ({row['kind']}) {state}" + (f": {why}" if why else ""),
                                    "journal": True})
            except Exception:  # noqa: BLE001 — a store without the mailbox tables has no live Mail rows to merge
                pass
    out.sort(key=lambda e: e.get("at") or 0)
    return out


# ----------------------------------------------------------------------------- who it is, and whether it covers

def registered(conversation: str | None, state: dict | None = None) -> dict | None:
    """The registered inbox session this conversation is, current or past → {session, title, page, current, stopped};
    None for any other conversation. oc_managers.caller_identity labels such a caller `Inbox-NNN` (kind inbox); only
    the current, not stood-down one may rule under Dan's standing permission (oc_steer.rules_refusal)."""
    if not conversation:
        return None
    from engine.seats import address
    s = seats()
    tenure = address.tenure_of(s.store, conversation)
    if tenure is None or tenure.role != ROLE or tenure.session != conversation:
        return None
    holder = s.holder(ROLE)
    return {"session": conversation, "title": tenure.title or "Inbox", "page": tenure.page,
            "current": bool(holder and holder.session == conversation), "stopped": tenure.ended_at is not None}


def _process_alive(entry: dict | None) -> bool | None:
    """Whether a recorded process still runs, through the shared witness (pid, start tick and boot id);
    None when it cannot be told. A record without a stored witness answers whether a live process exists."""
    if not entry or not entry.get("pid"):
        return False
    try:
        from proc_witness import proc_witness, witness_matches
        stored = entry.get("witness")
        if stored is None:
            return proc_witness(int(entry["pid"])) is not None
        if isinstance(stored, dict):
            return witness_matches(stored)
        return False
    except Exception:  # noqa: BLE001
        return None


def _claim_alive(claim: dict | None) -> bool | None:
    """Whether a fork doorbell's claim or delivery still has its process, by pid and start witness: False when it is
    gone or there is none; None when it cannot be told, which counts as alive (nothing it may still deliver is
    settled or batched)."""
    return _process_alive(claim) if claim else False


def open_items(state: dict, session: str | None = None) -> list[dict]:
    """The role's open items (``session`` is ignored: the queue is the role's, never a session's)."""
    from engine.seats import queue
    return queue.open_items(state)


def waiting(state: dict, session: str | None = None) -> list[dict]:
    """Held and urgent items not in a batch out with the primary: what the next batch carries (a stop claimed by a
    fork's doorbell is neither until settle_claims returns it). ``session`` is ignored."""
    from engine.seats import queue
    return queue.waiting(state)


def due_at(state: dict, session: str | None = None) -> float | None:
    """When the next batch goes out: at once for an urgent item, else the window's stored due time."""
    from engine.seats import queue
    return queue.due(state)


# @beacon[
#   id=oc-inbox-agent@status,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=One release's shim onto Seats' health of the inbox role (engine.seats.health): covering · starting (a new tenure within its 30-minute grace) · overdue (an item left new past 20 minutes, a due batch not out, or a holder its backend says is gone) · stopped; exit 0 · 3 · 4 · 5; plus how many programs the engine watches for the Manager on duty. Routes to the inbox while covering or starting. No backend read with check_host=False.,
# ]
def status(*, now: float | None = None, state: dict | None = None, check_host: bool = True, alive=None) -> dict:
    """The inbox role's one reading, in the shape `oc.sh managers`, the App and the host read."""
    now = time.time() if now is None else now
    state = load() if state is None else state
    reading = seats().health(ROLE, now=now, check_host=check_host, alive=alive)
    holder, facts = reading.holder, reading.facts
    current = holder.session if holder else None
    out = {"status": reading.state if reading.state in EXIT else "stopped", "session": current,
           "page": holder.page if holder else None, "title": holder.title if holder else None,
           "agent": holder.agent if holder else None, "started_at": holder.started_at if holder else None,
           "stopped_at": None, "last_wake_at": None, "next_wake_at": facts.get("due_at"), "wakes": 0,
           "host": facts.get("host"), "alive": facts.get("alive"), "reason": reading.reason,
           "open": facts.get("open", 0), "unhandled": facts.get("unhandled", 0), "due_at": facts.get("due_at"),
           "out": facts.get("out"), "watching": 0}
    out["watching"] = sum(1 for w in (state.get("watches") or {}).values() if w.get("state") in WATCHED)
    return out


def line(report: dict) -> str:
    """One line: the `oc.sh managers` Inbox: line and the text form of `status`."""
    title, sid = report.get("title"), report.get("session")
    who = f"{title} (role:{ROLE})" if title else (f"role:{ROLE}" if sid else "none")
    bits = [report["status"], who]
    if sid:
        bits.append(sid)
    if report.get("page"):
        bits.append(f"page {report['page']}")
    bits.append(report["reason"])
    if report.get("host"):
        bits.append(f"host: {report['host']}")
    return " · ".join(bits)


def target(*, state: dict | None = None, check_host: bool = True, now: float | None = None) -> dict | None:
    """The inbox agent as a steer target while it covers or is starting → {session, title, page, backend, status,
    reason}; None otherwise (programs then reach the Manager on duty as before)."""
    report = status(state=state, check_host=check_host, now=now)
    if report["status"] not in ("covering", "starting") or not report.get("session"):
        return None
    sid = str(report["session"])
    backend = "antigravity" if sid.startswith("agy-") else "claude" if sid.startswith("cc-") else "opencode"
    return {"session": report["session"], "title": report.get("title") or "Inbox",
            "page": report.get("page"), "status": report["status"], "reason": report["reason"],
            "backend": backend}


# ----------------------------------------------------------------------------- lifecycle: one release's shims onto Seats

class Retired(ValueError):
    """A retired holder's verb (§14.3): it prints the refusal line and changes nothing."""


def _caller_own() -> str | None:
    """The calling session id across OpenCode, Claude, and Antigravity.

    Uses the single runtime id in the environment when unambiguous; when several runtime ids are present
    (nested shells or tests inside another runtime), checks the nearest runtime (oc_standing.caller_session) first,
    then any env runtime id that holds or held the inbox.
    """
    present = [sid for sid in (os.environ.get("OPENCODE_SESSION_ID"),
                               os.environ.get("CC_CONTEXT_EXECUTION_ID"),
                               os.environ.get("AGY_CONTEXT_EXECUTION_ID")) if sid]
    if not present:
        return None
    if len(present) == 1:
        return present[0]
    try:
        from oc_standing import caller_session
        found = caller_session()
    except Exception:  # noqa: BLE001 — fall back to env vars in isolated callers
        found = None
    if found and registered(found):
        return found
    for sid in present:
        if registered(sid):
            return sid
    return found or present[0]


def _guard(session: str | None = None) -> None:
    """Refuse a retired inbox holder's verb, by the session id its runtime sets (else the one it names). A session
    that never held the inbox (the Manager by hand, a script) is not refused; nothing adopts it either."""
    own = _caller_own() or session
    if not own or not str(own).startswith(("cc-", "ses_", "agy-")):
        return
    hold = seats().holds(ROLE, own)
    if hold.tenure is not None and not hold.ok:
        raise Retired(hold.refusal)


# @beacon[
#   id=oc-inbox-agent@beat,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=One release's shim: whether this session holds the inbox. It adopts no one (only a handover changes the holder: a hand-launched inbox is adopted by oc.sh standing hand-over inbox --to SESSION); a retired holder is refused.,
# ]
def beat(session: str, page: str | None = None, *, now: float | None = None, state_dir=None) -> tuple[dict, str | None]:
    _guard(session)
    report = status(now=now, check_host=False)
    if report.get("session") == session:
        return report, None
    return report, (f"{session} does not hold the inbox ({report.get('title') or 'nobody'} does): nothing adopts a "
                    f"session but a handover. To make it the inbox: oc.sh standing hand-over inbox --to {session}")


# @beacon[
#   id=oc-inbox-agent@stop,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=One release's shim for oc.sh standing stop inbox: stands the holder down (Seats.stand_down, told through the Door); it never signals or ends a process. Programs' messages then reach the primary. A session that does not hold the inbox is refused.,
# ]
def stop(session: str, *, now: float | None = None, state_dir=None) -> dict:
    now = time.time() if now is None else now
    holder = seats().holder(ROLE)
    if holder is None or holder.session != session:
        raise ValueError(f"{session} does not hold the inbox ({holder.title if holder else 'nobody'} does): "
                         "nothing to stop")
    seats().stand_down(ROLE, now=now)
    log_event("stop", state_dir=state_dir, now=now, session=session)
    return status(now=now, check_host=False)


def agent_for(model: str | None, agent: str | None) -> tuple[str | None, str | None]:
    """--model (grok · kimi · gpt) or --agent → (the quick agent, a warning); (None, None): the role's ladder picks.
    An unknown model name warns and leaves the pick to the ladder."""
    if agent:
        return agent, None
    if not model:
        return None, None
    key = model.strip().lower()
    key = {"grok47": "grok", "kimi31": "kimi", "kimi31-max": "kimi", "sol": "gpt", "sol61": "gpt",
           "sol61-xhigh": "gpt"}.get(key, key)
    if key in MODELS:
        return MODELS[key], None
    return None, f"--model {model!r} is not grok, kimi or gpt: the inbox ladder picks (pass --agent for any other seat)"


class _Launcher:
    """A test's launcher(page, title, agent, target) as handover's Starter: the page given, the seat it starts."""

    def __init__(self, launcher, page):
        from engine.seats.handover import RealStarter
        self.launcher, self.given, self.real = launcher, page, RealStarter()

    def pick(self, role):
        return self.real.pick(role)

    def template(self, role):
        return self.real.template(role)

    def page(self, role, title, text):
        return self.real.page(role, title, text)

    def start(self, role, page, title, agent, *, explicit):
        return self.launcher(page, title, agent, str(role.target))


# @beacon[
#   id=oc-inbox-agent@start,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=One release's shim for oc.sh standing hand-over inbox (Seats.hand_over: the role's ladder seat, a page from the inbox's launch template unless --page names one, the start, then the stand-down line to the predecessor). Never two inbox agents: a covering or starting holder is handed over only with --successor-of naming it. The number and title are the role's; the queue and watches need no moving (they are the role's).,
# ]
def start(page: str | None = None, *, successor_of: str | None = None, title: str | None = None,
          agent: str | None = None, target_fraction: str = TARGET, now: float | None = None, state_dir=None,
          launcher=None, check_host: bool = True, alive=None) -> dict:
    now = time.time() if now is None else now
    s = seats()
    current = status(now=now, check_host=check_host, alive=alive)
    holder = s.holder(ROLE)
    if successor_of and (holder is None or successor_of != holder.session):
        raise ValueError(f"--successor-of {successor_of}: the current inbox agent is {current['session'] or 'none'}")
    if current["status"] in ("covering", "starting") and successor_of != current["session"]:
        raise ValueError(f"{current['session']} is {current['status']}: never two inbox agents. Hand over with "
                         f"--successor-of {current['session']}, or stop it first.")
    if title:
        raise ValueError(f"--title {title}: the inbox's titles come from its one number (the next one is assigned "
                         "by the handover)")
    done = s.hand_over(ROLE, page=page, agent=agent, expect=holder.number if holder else 0, now=now,
                       starter=_Launcher(launcher, page) if launcher else None)
    if done.pick and done.pick != "named":
        print(f"🎛️ inbox agent: {done.agent} · {done.pick}", flush=True)
    log_event("start", state_dir=state_dir, now=now, session=done.session, title=done.title, page=done.page,
              agent=done.agent, successor_of=successor_of)
    return status(now=now, check_host=False)


# ----------------------------------------------------------------------------- items: what came in

_AP_INPUT = re.compile(r"^\[ap:[A-Za-z0-9]{4,}\]$")    # a bare [ap:CORE] as a reply address
_AP_HANDLE = re.compile(r"^\[ap:[A-Z0-9]{4,}\]$")      # the docket's program handle form


def _canonical_asker(reply: str | None, program: str | None, sid: str | None = None) -> str:
    """The asker one item's decision records: its sender's address in the mailbox's canonical forms
    (engine.msg.vocab.parse_recipient), read from the reply first, then a bare [ap:…] reply, a bare session id, the
    item's program, or its session id; ``manager`` when nothing parses. Never raises: an item already in the queue must
    still open its decision."""
    from engine.msg.vocab import InvalidRecipient, parse_recipient
    candidates: list[str] = []
    text = str(reply or "").strip()
    if text:
        candidates.append(text)
        if _AP_INPUT.fullmatch(text):
            candidates.append(f"program:{text}")
        if text.startswith(("cc-", "agy-", "ses_")):
            candidates.append(f"session:{text}")
    program = str(program or "").strip()
    if _AP_HANDLE.fullmatch(program):
        candidates.append(f"program:{program}")
    sid = str(sid or "").strip()
    if sid.startswith(("cc-", "agy-", "ses_")):
        candidates.append(f"session:{sid}")
    for candidate in candidates:
        try:
            return parse_recipient(candidate)
        except InvalidRecipient:
            continue
    return "manager"


def _ensure_decision_for_item(item: dict, *, decider: str, now: float) -> str:
    """One inbox item's decision, idempotently (engine.dk.Docket.open): D-N is opened OUTSIDE the seats transaction —
    the store refuses widening one module's transaction into another — keyed BOTH by ``inbox:<n>`` and its integer
    Mail id when present, referenced by its 📥 token. An item already carrying a decision keeps it. Docket.ensure runs
    first: admit/hold may run before anyone else opened the docket on a cold store. → the decision's id."""
    existing = item.get("decision_id")
    if isinstance(existing, str) and existing.startswith("D-"):
        return existing
    from engine.dk import Docket
    s = seats()
    Docket.ensure(s.store)   # its schema step is a write of its own: never inside the queue's transaction
    n = int(item["n"])
    message_id = item.get("mail_id")
    if type(message_id) is not int:
        message_id = item.get("message_id") if type(item.get("message_id")) is int else None
    program = str(item.get("program") or "").strip()
    row = Docket(s.store).open(
        asker=_canonical_asker(item.get("reply"), item.get("program"), item.get("sid")),
        decider=decider,
        program=program if _AP_HANDLE.fullmatch(program) else None,
        message=message_id,
        key=f"inbox:{n}",
        refs=[{"kind": "inbox", "ref": f"{TOKEN}{n}"}],
        now=now,
    )
    return row["id"]


# @beacon[
#   id=oc-inbox-agent@admit,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=Admit a local synchronous inbox item for check-in, pending relay, alert or ring, retaining its sender, reply route and delivery class. Local arrived alone makes it visible; Mail steers instead use queue reservation, atomic seats+msg binding and on_mail_settled. A typed local question opens its one D-n outside the Seats transaction, keyed inbox:n, for later holds and Desk offers to reuse.,
# ]
def admit(*, session: str, sender: str, sender_kind: str, program: str | None, reply: str | None, sid: str | None,
          verb: str, under: str | None, text: str, now: float | None = None, state_dir=None, kinds=None,
          verdict=None) -> int:
    """`kinds` and `verdict`: a structured message's kinds and its class from the delivery table, recorded on the item
    (hold applies that class, whatever the inbox's flag). A typed question opens its D-N before the send and stamps
    `decision_id` on the item (the decisions dossier's one identity), so every later hold and Desk offer reuses it."""
    now = time.time() if now is None else now
    with transaction(state_dir) as state:
        n = int(state.get("next_item") or 1)
        state["next_item"] = n + 1
        item = {
            "n": n, "session": session, "at": now, "state": "sending", "sender": sender, "sender_kind": sender_kind,
            "program": program, "reply": reply, "sid": sid, "verb": verb, "under": under, "text": text,
            **({"kinds": list(kinds)} if kinds else {}),
            **({"delivery_class": verdict.cls, "delivery_why": verdict.why} if verdict is not None else {})}
        state.setdefault("items", {})[str(n)] = item
    if any(str(k).lower() == "question" for k in (kinds or ())):
        # The decision is a "dk" write of its own: opening it inside the seats transaction would be refused.
        decider = "dan" if any(str(k).lower() in ("for-dan", "rtm-halt") for k in kinds) else "desk"
        did = _ensure_decision_for_item(item, decider=decider, now=now)
        with transaction(state_dir) as state:
            state["items"][str(n)]["decision_id"] = did
    return n


def arrived(n: int, *, message_id: str | None = None, conversation: str | None = None, record: str | None = None,
             now: float | None = None, state_dir=None, pending_retry: dict | None = None) -> None:
    """Arrive a synchronous local item once; Mail-bound ingress settles inside Mail's own transaction."""
    now = time.time() if now is None else now
    with transaction(state_dir) as state:
        item = (state.get("items") or {}).get(str(n))
        if item is None or item.get("state") != "sending":
            return
        item.update(state="new", at=now, message_id=message_id)
        if pending_retry is not None:
            item["arrival_retry"] = dict(pending_retry)
        else:
            item.pop("arrival_retry", None)
        fields = {k: item.get(k) for k in ("session", "sender", "sender_kind", "program", "reply", "verb", "under",
                                           "text")}
    log_event("in", state_dir=state_dir, now=now, n=n, message_id=message_id, conversation=conversation, **fields)


def tagged(n: int, text: str) -> str:
    """The message body as the inbox reads it: its item number first, so its dispositions can name it."""
    return f"{TOKEN}{n} · {text}"


def _item(state: dict, n, *, allow_undelivered: bool = False) -> dict:
    item = (state.get("items") or {}).get(str(int(n)))
    if item is None or item.get("state") == "sending":
        raise ValueError(f"no inbox item {n} (`oc.sh inbox_agent queue` lists the open ones)")
    if item.get("state") == "undelivered" and not allow_undelivered:
        raise ValueError(f"inbox item {n} is undelivered and cannot be disposed of or requeued")
    if item.get("state") in FOR_CALL:
        who = (item.get("claim") or item.get("delivery") or {}).get("fork") or "a fork"
        raise ValueError(f"item {n} is {item['state']} for {who}'s doorbell, which brings it to the Manager; if that "
                         "call ends first it returns to the batch by itself: leave it")
    return item


def delivery_of(item: dict, *, urgent: bool = False):
    """The delivery table's verdict for one item (spec §17, engine.seats.policy, Dan's ruling [ap:5SZ1TM]): the class
    recorded where it entered (a ring's event; a notice's sender and kinds), else the kinds its sender and opening show,
    else the inbox's own disposition (hold, hold --urgent, a check-in's finding) with its program's class (a held
    message of a program Dan waits on, or of a critical one, goes at once)."""
    from engine.seats import policy
    if item.get("delivery_class") in policy.CLASSES:
        kinds = item.get("kinds") or [None]
        return policy.Verdict(item["delivery_class"], kinds[0], None, item.get("delivery_why") or "classed where it "
                              "entered")
    kinds = item.get("kinds") or policy.kind_of(item.get("sender"), item.get("text"))
    if not kinds:
        kinds = ["urgent" if urgent else "finding" if item.get("sender_kind") == "checkin" else "hold"]
    return policy.classify(kinds, sender=item.get("sender"), program=item.get("program"), store=seats().store)


# @beacon[
#   id=oc-inbox-agent@hold,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=The inbox's disposition for anything that needs a decision: item N joins the next batch with the inbox's one- or two-line summary and the sender's recommendation, its class the delivery table's (delivery_of, engine.seats.policy) and the deciding kind recorded on the item (delivery_kind: hold, urgent or finding for free text, else the event or notice kind recorded where it entered): at once (urgent: the keeper sends it now) for what the table sends at once (a held message of a program Dan waits on or a critical one, the model's --urgent on free text, a class recorded where it entered), else batch; an urgent item the batch's one rule leaves to the Desk first (engine.seats.batch._desk_first: a message held by the hold row, a program's question or a HALT stated only in its words; a question ring) is offered to the Desk before the primary, which gets at once what the Desk does not take, and the result and the log say so (desk_first); the first item into an empty window opens it at the table's window (15 minutes, always: no posture read). A class recorded where the item entered (a ring, a notice) outranks the model's --urgent. A retired holder is refused. A ring the keeper decided is held by oc_inbox_agent.ring (wake=False): a script's disposition, not a wake of the inbox. A non-log-only hold also opens the item's one D-N decision when it carries none (Docket.open, outside the seats transaction, keyed inbox:<n> or its integer message id, referenced by 📥<n>) and stamps decision_id; an item that already carries one keeps it, with zero extra docket writes.,
# ]
def hold(n: int, summary: str, *, recommends: str | None = None, urgent: bool = False, session: str | None = None,
         now: float | None = None, state_dir=None, wake: bool = True) -> dict:
    """`wake` False: a ring is held by `ring` (a script, not a wake of the inbox model). → {n, due, urgent, window,
    delivery (the class), why (the table's words), logged (log only: settled, never sent), desk_first (at once, but
    offered to the Desk before the primary)}. A held item carries its one D-N decision (`decision_id`, reused when it
    was already opened — a typed question's admission, or an earlier hold) for the Desk offer to read."""
    from engine.seats import policy
    now = time.time() if now is None else now
    summary = " ".join(str(summary or "").split())
    recommends = " ".join(str(recommends or "").split()) or None   # one line in the batch, as the summary is
    if not summary:
        raise ValueError("--text or --text-file: one or two lines saying what the item asks")
    if wake:
        _guard(session)
    every = policy.window()
    # Classed outside the queue's transaction (a program's class may read the status page); what it reads of the item
    # (its sender, text, program, kinds, recorded class) never changes after admission.
    verdict = delivery_of(_item(load(state_dir), n), urgent=urgent)
    first = False
    desk_first = False
    snapshot = None
    with transaction(state_dir) as state:
        item = _item(state, n)
        if item["state"] not in ("new", "held", "urgent"):
            raise ValueError(f"item {n} is already {item['state']}")
        if verdict.cls == policy.LOG_ONLY:
            item.update(state="done", summary=summary, settled_at=now, note=f"log only: {verdict.why}")
        else:
            at_once = verdict.cls == policy.AT_ONCE
            if not waiting(state) and not at_once:
                state["window"] = {"opened_at": now, "every": every, "due_at": now + every, "why": f"{TOKEN}{n} held"}
            # delivery_kind: the kind that decided its class, which the batch reads to offer a question to the Desk
            # before the primary (engine.seats.batch._desk_first); an item held before it was recorded keeps the copy
            item.update(state="urgent" if at_once else "held", summary=summary, recommends=recommends, held_at=now,
                        delivery_kind=verdict.kind)
            first = at_once and _desk_first(item)
            desk_first = _desk_first(item)
            snapshot = dict(item)
        due = due_at(state)
        window = state.get("window")
    if verdict.cls == policy.LOG_ONLY:
        log_event("done", state_dir=state_dir, now=now, n=n, note=f"log only (the delivery table): {verdict.why}")
        return {"n": n, "due": None, "urgent": False, "window": window, "delivery": verdict.cls, "why": verdict.why,
                "logged": True}
    at_once = verdict.cls == policy.AT_ONCE
    # The item's one decision: opened outside the seats transaction (a "dk" write of its own), then stamped. An item
    # that already carries one — a typed question's admission, an earlier hold — keeps it with no docket write at all.
    existing = snapshot.get("decision_id") if snapshot is not None else None
    if snapshot is not None and not (isinstance(existing, str) and existing.startswith("D-")):
        kinds = {str(k).lower() for k in (snapshot.get("kinds") or ())}
        decider = "desk" if desk_first else ("dan" if kinds & {"for-dan", "rtm-halt"} else "primary")
        did = _ensure_decision_for_item(snapshot, decider=decider, now=now)
        with transaction(state_dir) as state:
            item = (state.get("items") or {}).get(str(n))
            if item is not None and not (isinstance(item.get("decision_id"), str)
                                         and item["decision_id"].startswith("D-")):
                item["decision_id"] = did
    log_event("urgent" if at_once else "held", state_dir=state_dir, now=now, n=n, summary=summary,
              recommends=recommends, due=due, delivery=verdict.cls, why=verdict.why,
              **({"desk_first": True} if first else {}))
    return {"n": n, "due": due, "urgent": at_once, "window": window, "delivery": verdict.cls, "why": verdict.why,
            "asked": urgent, "desk_first": first}


# @beacon[
#   id=oc-inbox-agent@finding,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=Hold the hourly check-in's finding as an inbox item, or record it as known. Remember its KEY across successors; --again holds a reminder. A program whose stop already rang (its watch rests, rang) is one item, never two.,
# ]
def finding(key: str, text: str, *, program: str | None = None, recommends: str | None = None, urgent: bool = False,
            again: bool = False, known: bool = False, session: str | None = None, now: float | None = None,
            state_dir=None) -> dict:
    now = time.time() if now is None else now
    key, text = " ".join(str(key or "").split()), " ".join(str(text or "").split())
    if not key or not text:
        raise ValueError("a finding needs its KEY and --text or --text-file")
    _guard(session)
    state = load(state_dir)
    holder = seats().holder(ROLE)
    owner = holder.session if holder else session
    if not owner:
        raise ValueError("nobody holds the inbox")
    seen = (state.get("findings") or {}).get(key)
    if seen and not again:
        return {"key": key, "held": False, "seen": seen}
    if known:
        with transaction(state_dir) as st:
            st.setdefault("findings", {})[key] = {"at": now, "state": "known", "session": owner}
        log_event("known", state_dir=state_dir, now=now, key=key, text=text)
        return {"key": key, "held": False, "known": True}
    rung = next((w for w in (state.get("watches") or {}).values() if program and not again and w.get("state") == "rang"
                  and ap_core(w.get("program")) == ap_core(program)), None)
    if rung:   # its watch already rang for this program's stop, and the program has taken no input since: one item
        seen = {"at": rung.get("rang_at") or now, "state": "rung", "n": rung.get("last_item"), "session": owner}
        with transaction(state_dir) as st:
            st.setdefault("findings", {})[key] = seen
        log_event("merged", state_dir=state_dir, now=now, n=seen["n"], key=key, program=program, by="check-in")
        return {"key": key, "held": False, "seen": seen}
    title = holder.title if holder else "Inbox"
    summary = f"Reminder (first reported {hhmm(seen['at'])} UTC): {text}" if seen else text
    n = admit(session=owner, sender=f"{title} check-in", sender_kind="checkin", program=program, reply=None, sid=None,
              verb="writes", under=None, text=summary, now=now, state_dir=state_dir)
    arrived(n, now=now, state_dir=state_dir)
    result = hold(n, summary, recommends=recommends, urgent=urgent, session=owner, now=now, state_dir=state_dir)
    with transaction(state_dir) as st:
        st.setdefault("findings", {})[key] = {"at": (seen or {}).get("at", now), "state": "reported", "n": n,
                                               "session": owner, "reminded_at": now if seen else None}
    return {**result, "key": key, "held": True, "reminder": bool(seen)}


# @beacon[
#   id=oc-inbox-agent@pending_relay,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=A fork that ended STEERED pending leaves one held batch item while the inbox covers or is starting, so an unlaunched relay comes back to the Manager in a batch (its class the delivery table's for a held message: at once for a program Dan waits on or a critical one). Deduped by receipt. Not covering, or no inbox: nothing filed. The engine's keeper sends the batch that carries it (nothing to arm).,
# ]
def pending_relay(receipt: str, text: str, *, program: str | None = None, recommends: str | None = None,
                  now: float | None = None, state_dir=None) -> dict:
    """File one pending-relay item for the batch, or filed=False when no covering inbox can hold it.

    The doorbell calls this after a fork's STEERED pending report. A second call for the same
    receipt does not file again. wake=False: a script's item, not a wake of the inbox model."""
    now = time.time() if now is None else now
    receipt = " ".join(str(receipt or "").split())
    text = " ".join(str(text or "").split())
    if not receipt or not text:
        return {"filed": False, "why": "missing"}
    report = status(now=now, state=load(state_dir), check_host=False)
    if report.get("status") not in ("covering", "starting") or not report.get("session"):
        return {"filed": False, "why": report.get("status") or "stopped"}
    key = f"pending relay {receipt}"
    seen = (load(state_dir).get("findings") or {}).get(key)
    if seen:
        return {"filed": False, "why": "already", "seen": seen, "key": key}
    owner = report["session"]
    # sender "forklift" is the stored value for any fork's pending relay (kept: items already filed read the same).
    n = admit(session=owner, sender="forklift", sender_kind="pending-relay", program=program, reply=None,
              sid=None, verb="writes", under=None, text=text, now=now, state_dir=state_dir)
    arrived(n, now=now, state_dir=state_dir)
    held = hold(n, text, recommends=recommends, session=owner, now=now, state_dir=state_dir, wake=False)
    with transaction(state_dir) as st:
        st.setdefault("findings", {})[key] = {"at": now, "state": "reported", "n": n, "session": owner}
    return {"filed": True, "n": n, "due": held["due"], "urgent": held["urgent"], "key": key}


# @beacon[
#   id=oc-inbox-agent@alert,
#   slice_labels=opc-allocator-agent,opc-engine,
#   kind=ast,
#   comment=The engine's own alert to the Manager on duty (the Switchboard's nobody_home, its context watchdog's second firing), through the ingress a watch's ring uses: classed once by the delivery table for its event kind, sender and program (engine.seats.policy: a death of a program Dan waits on or a critical one at once, else the table's class), admitted with that class recorded and held by script (hold, wake=False): at once an urgent item the keeper's batch sends the primary on its next pass, batch the window, log only journalled and never sent. The primary is resolved when the batch is sent. → {n, to, delivery, why}.,
# ]
def alert(text: str, *, kind: str, program: str | None, sender: str, reply: str | None = None,
          now: float | None = None, state_dir=None) -> dict:
    """One structured alert from the engine to the Manager on duty, held like a ring (see the beacon)."""
    from engine.seats import policy
    now = time.time() if now is None else now
    verdict = policy.classify(kind, sender=sender, program=program, store=seats().store)
    summary = " ".join(str(text or "").split())
    if verdict.cls == policy.LOG_ONLY:
        log_event("logged", state_dir=state_dir, now=now, sender=sender, kinds=[kind], program=program,
                  summary=summary[:300], why=verdict.why)
        return {"n": None, "to": "log", "delivery": verdict.cls, "why": verdict.why}
    holder = seats().holder(ROLE)
    n = admit(session=holder.session if holder else "-", sender=sender, sender_kind="engine", program=program,
              reply=reply, sid=None, verb="writes", under=None, text=text, now=now, state_dir=state_dir,
              kinds=[kind], verdict=verdict)
    arrived(n, now=now, state_dir=state_dir)
    got = hold(n, summary, now=now, state_dir=state_dir, wake=False)
    return {"n": n, "to": "the primary, at once" if got["urgent"] else "inbox", "delivery": got["delivery"],
            "why": got["why"]}


# @beacon[
#   id=oc-inbox-agent@done,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=The inbox's disposition for pure bookkeeping (an acknowledgement, a report that needs no reply, a progress note, a record-only receipt): item N is settled with an optional note, sends nothing and never reaches the primary.,
# ]
def done(n: int, note: str | None = None, *, session: str | None = None, now: float | None = None,
         state_dir=None) -> dict:
    now = time.time() if now is None else now
    _guard(session)
    with transaction(state_dir) as state:
        item = _item(state, n)
        item.update(state="done", note=note, settled_at=now)
    log_event("done", state_dir=state_dir, now=now, n=n, note=note)
    return item


# @beacon[
#   id=oc-inbox-agent@dismiss,
#   slice_labels=opc-engine,opc-mail,
#   kind=ast,
#   comment=Close one inbox item for good with a non-empty reason: state dismissed, dismissed_reason kept, cleared_at and settled_at stamped together so the retention predicate sees a settled row and queue.prune may remove its body. A retired holder is refused; the reason is required before anything is written.,
# ]
def dismiss(n: int, reason: str, *, session: str | None = None, now: float | None = None,
            state_dir=None) -> dict:
    """Dismiss item N with a reason: it leaves every open view and the batch for good."""
    reason = str(reason or "").strip()
    if not reason:
        raise ValueError("--reason must be non-empty")
    now = time.time() if now is None else now
    _guard(session)
    with transaction(state_dir) as state:
        item = _item(state, n)
        item.update(state="dismissed", dismissed_reason=reason, cleared_at=now, settled_at=now)
    log_event("dismissed", state_dir=state_dir, now=now, n=n, reason=reason)
    return item


# @beacon[
#   id=oc-inbox-agent@requeue,
#   slice_labels=opc-engine,opc-mail,
#   kind=ast,
#   comment=Return a dismissed or stalled item to held as a fresh queue entry: unanswered_asked back to 0, cleared_at and settled_at cleared, held_at reset, and dismissed_reason and stalled_at dropped, so the next unanswered replies are counted again from zero and the retention rule cannot take it.,
# ]
def requeue(n: int, *, session: str | None = None, now: float | None = None, state_dir=None) -> dict:
    """Return item N to held with a clean unanswered count and no settled or cleared stamp."""
    now = time.time() if now is None else now
    _guard(session)
    with transaction(state_dir) as state:
        item = _item(state, n)
        item.update(state="held", unanswered_asked=0, cleared_at=None, settled_at=None, held_at=now)
        item.pop("dismissed_reason", None)
        item.pop("stalled_at", None)
    log_event("requeued", state_dir=state_dir, now=now, n=n)
    return item


def show(n: int, *, state_dir=None) -> dict:
    """Item N whole, whatever its state: the read-only view ``dismiss`` and ``requeue`` act on."""
    return _item(load(state_dir), n, allow_undelivered=True)


# @beacon[
#   id=oc-inbox-agent@reply,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=The inbox's own answer to item N's sender, one recorded steer to the sender's own reply route: bookkeeping as `Inbox-NNN writes:` (where a record is, a queue confirmation), or with rules=True (`inbox_agent rule N`) its ruling on a halt the halt bar clearly answers, `Inbox-NNN rules, under [ap:9YT8P2]:`, its own under Dan's standing permission and never Dan's or the primary's (logged ruled). Everything else goes to the primary in a batch.,
# ]
def reply(n: int, text: str, *, rules: bool = False, session: str | None = None, now: float | None = None,
          state_dir=None, send=None) -> int:
    now = time.time() if now is None else now
    _guard(session)
    state = load(state_dir)
    item = _item(state, n)
    program, sid = route_of(item)
    if not program:
        raise ValueError(f"item {n} from {item.get('sender')} takes no {'ruling' if rules else 'reply'} (no reply "
                         "route): settle it with done, or hold it for the batch")
    import oc_steer
    verb = ["--rules", "--under", oc_steer.INBOX_PERMISSION] if rules else ["--asks"]
    target = ["--manager", program] if program in seats().roles.roles else [program]   # a role: its holder now
    with tempfile.NamedTemporaryFile("w", suffix=".md", prefix=f"{'rule' if rules else 'reply'}-", delete=False,
                                     encoding="utf-8") as scratch:
        scratch.write(text)
    argv = target + verb + ["--record", "--file", scratch.name] + (["--sid", sid] if sid else [])
    rc, out = (send or steer)(argv)
    with transaction(state_dir) as state:
        item = _item(state, n)
        if rc == 0:
            item.update(state="ruled" if rules else "answered", note=text, settled_at=now)
    log_event("ruled" if rules else "replied", state_dir=state_dir, now=now, n=n, to=program, sid=sid, text=text,
              rc=rc, **({"under": oc_steer.INBOX_PERMISSION, "record": record_handle(out)} if rules else {}))
    if rc != 0:
        print(out[-2000:])
    return rc


# ----------------------------------------------------------------------------- one steer, in this process

def steer(argv: list[str], *, relay: dict | None = None, on_dispatch=None,
          quiet: bool = True, engine: str | None = None) -> tuple[int, str]:
    """One `oc.sh steer` in this process, so the label and route come from oc_steer itself and the caller's identity
    is this session's own → (exit code, its printed output). `relay` (the primary's number, authority and this inbox's
    title), `on_dispatch` (the pending Mail receipt, never delivery) and `engine` (the engine's own label, for
    the watch's owner card: P3 §4.6) are reachable from code only."""
    import oc_steer
    buf = io.StringIO()
    stream = buf if quiet else sys.stdout
    with contextlib.redirect_stdout(stream), contextlib.redirect_stderr(stream):
        try:
            ns = oc_steer.build_parser().parse_args(argv)
            ns.relay, ns.on_dispatch, ns.engine = relay, on_dispatch, engine
            rc = asyncio.run(oc_steer.run(ns))
        except SystemExit as e:
            rc = e.code if isinstance(e.code, int) else 1
            if not isinstance(e.code, int) and e.code:
                print(e.code)
    return (0 if rc is None else int(rc)), buf.getvalue()


def record_handle(output: str) -> str | None:
    m = re.search(r"📨 recorded under .*? → (\[ap:[A-Z0-9]+\])", output or "")
    return m.group(1) if m else None


# ----------------------------------------------------------------------------- batches: the role's batch duty

def wait_reply(conversation: str, message_id: str, *, deadline: float) -> tuple[str, str]:
    """The primary's reply to one message, read from its own conversation (oc_ask's answer window: the turn it
    opened, or the rest of the turn it landed in), using native turn_reply for agy ids and its exact original UUID."""
    import oc_ask
    if str(conversation).startswith("agy-"):
        import oc_agy
        return oc_ask.wait_agy(oc_agy.connect(wait=True), conversation, message_id,
                               deadline=deadline)
    if str(conversation).startswith("cc-"):
        import oc_claude
        host = oc_claude.connect(require_seats=False, wait=True)
        return oc_ask.wait_claude(host, conversation, message_id, deadline=deadline, out=lambda *_: None)
    verdict, text, _ = oc_ask.wait_opencode(conversation, message_id, deadline=deadline, out=lambda *_: None)
    return verdict, text


def _session_of(session: str | None) -> str | None:
    """The session a verb speaks for: the one named, else this runtime's own when it ever held the inbox, else the
    inbox's holder now."""
    if session:
        return session
    own = _caller_own()
    if own and registered(own):
        return own
    holder = seats().holder(ROLE)
    return holder.session if holder else None


# @beacon[
#   id=oc-inbox-agent@tick,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=A by-hand pass of the inbox role's batch duty (engine.seats.batch.advance, the keeper's step every pass): steps until it waits: compose at the window's stored due time (--now: at once, urgent), send to the primary through the Door once its turn is closed, read the reply once, relay each line once. No background process and nothing to arm: the keeper advances it every five seconds.,
# ]
def tick(*, now_flag: bool = False, steps: int = 8, out=print, **world) -> int:
    """Run the batch duty's steps by hand until one does nothing (at most ``steps``) → 0. ``world``: advance's
    injectable readers and senders (primary, reader, relay, log, publisher), for tests."""
    from engine.seats import batch
    s = seats()
    did = 0
    for i in range(max(1, steps)):
        said = batch.advance(s, ROLE, force=now_flag and i == 0, **world)
        if not said:
            break
        did += 1
        out(f"📦 {said}")
    if not did:
        out("Nothing waits or is due: no batch step to take.")
    return 0


# ----------------------------------------------------------------------------- watches: the programs' stops

WATCHED = ("open", "rang")   # a live watch: waiting for its target's next turn end (open), or its last one rang (rang)
WAIT_TAIL = 3000             # characters of final text a ring reads (a zero-second `seat wait`)
LAST_WORDS = 600             # raw last words retained in the ring record
LAST_WORDS_EXCERPT = 160     # maximum characters in the batch teaser, including any omission marks
NEEDS_LOOK = ("halt",)       # ring kinds the inbox model reads itself (the halt bar)
NORMAL = ("waiting", "rested")   # ring kinds that are normal conditions, rung only when the delivery table sends them
#                                 (an unreadable table sends everything): said as themselves, never a stop
_RULE_LINE = re.compile(r"^\s*[-─━]{20,}\s*$")
_QUICK_PIN = re.compile(r"📌 (?:result \S+|no result yet) · quick_state \S+ · program \S+")
_SENTENCE_TOKEN = re.compile(r"""`+[^`]+`+|(?P<end>[.!?]+["'”’)\]*_]*)(?=\s|$)""")
_ABBREVIATION = re.compile(r"(?:\b(?:e\.g|i\.e|mr|mrs|ms|dr|prof|vs)|\b(?:[a-z]\.)+[a-z])\.$", re.I)
CAUSE_WORDS = {"relay": "the inbox's relay of the primary's answer", "ask": "a question (oc.sh ask)",
               "dan": "Dan's ruling", "manager": "a Manager's steer", "resume": "its launch or resume",
               "notice": "a notice", "peer": "a message from its program", "unknown": "an input of unknown cause"}


def _is_session(handle) -> bool:
    return str(handle or "").strip().startswith(("cc-", "ses_", "agy-"))


def _ap(handle) -> str | None:
    core = ap_core(handle)
    return f"[ap:{core}]" if core and re.fullmatch(r"[A-Z0-9]{4,}", core) else None


def _sent(state: dict) -> set:
    """The item numbers out with the primary in a sent batch."""
    from engine.seats import queue
    return queue.sent_items(state)


def _ever_out(state: dict, n: int) -> bool:
    """Item N is or was in a batch composed for the primary (any but an unsent one): never claimed or delivered."""
    return any(n in (b.get("items") or []) for b in (state.get("batches") or {}).values() if b.get("state") != "unsent")


def _witness(pid: int):
    try:
        from claude_headless.host import witness
        return witness(pid)
    except Exception:  # noqa: BLE001
        return None


def _watches():
    from engine.switchboard import watches
    return watches


def keeper_alive(now: float | None = None) -> tuple[bool, str]:
    """(whether the engine's keeper runs: a pass within five minutes, the watches' one detector, why not)."""
    from engine.seats import health
    beat = health.keeper(seats().store)
    now = time.time() if now is None else now
    if beat is None:
        return False, "the engine's keeper has never run on this store"
    if now - beat["at"] > health.STALE_AFTER:
        return False, f"the engine's keeper has not run since {hhmm(beat['at'])} UTC"
    return True, f"the engine's keeper runs (pass {beat.get('pass')})"


CONDUCTOR_READ = 90.0       # seconds a watch's registration waits for Meta's fresh read of a program's Conductor


def _conductor_now(program: str) -> str | None:
    """Read Room's current program holder off the caller's event loop, retaining the existing watch-read budget."""
    from engine.room import Room
    from oc_common import run_bounded
    async def read():
        return await asyncio.to_thread(lambda: Room.open().program(program, fresh=True))
    answer = run_bounded(read, CONDUCTOR_READ)
    if answer.get("error"):
        raise RuntimeError(answer["error"].get("message") or "Room holder authority is unknown")
    return ((answer.get("data") or {}).get("holder") or {}).get("session")


def describe_target(handle: str) -> dict:
    """Resolve a current program holder or a session's canonical program, socket and role through Room."""
    h = str(handle or "").strip().strip("`'\"")
    if not _is_session(h):
        program = _ap(h)
        if not program:
            raise ValueError(f"{handle!r} is neither a session id (cc-…, ses_…, agy-…) nor a program root ([ap:PROG])")
        try:
            return {"target": _conductor_now(program), "program": program, "conductor": True, "why": None}
        except Exception as exc:  # noqa: BLE001 - the keeper looks for its Conductor again
            return {"target": None, "program": program, "conductor": True,
                    "why": f"its Conductor could not be read now ({' '.join(str(exc).split())[:120]})"}
    try:
        from oc_stamp import ap_handle
        from engine.room import Room
        from oc_common import run_bounded
        async def read():
            return await asyncio.to_thread(lambda: Room.open().session(h, fresh=True))
        answer = run_bounded(read, CONDUCTOR_READ)
        if answer.get("error"):
            raise RuntimeError(answer["error"].get("message") or "Room session authority is unknown")
        current = answer.get("data") or {}
        socket = current.get("socket")
        conductor = ("conductor" in (current.get("role"), current.get("kind"), current.get("lifetime_class"))
                     and "conductor_fork" not in (current.get("kind"), current.get("lifetime_class")))
        return {"target": current.get("id") or h, "program": _ap(current.get("program")),
                "socket": ap_handle(socket) or socket, "conductor": conductor, "why": None}
    except Exception as exc:  # noqa: BLE001 - watched as given: its stop still rings
        return {"target": h, "program": None, "socket": None, "conductor": False,
                "why": f"its own record could not be read ({' '.join(str(exc).split())[:120]})"}


def _describe_agy(handle: str) -> dict:
    """Keep the exact Neon-id adapter while delegating all identity and holder facts to Room."""
    import oc_agy
    eid = oc_agy.exact_id(handle)
    if not eid:
        return {"target": handle, "program": None, "conductor": False,
                "why": "not an exact agy- id: Meta knows a native session by its whole agy-‹uuid›"}
    return describe_target(eid)


# @beacon[
#   id=oc-inbox-agent@watch,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=Registers one program or session with the engine's watches (engine.switchboard.watches.register: owner the Manager on duty, resolved when it rings), whether or not the inbox covers; a launcher that supplies the Conductor and program needs no record read. Reuses an open watch, opens a rang one again on a new run (its last facts kept), follows a program's new Conductor id. registered stays True; keeper False (the engine's keeper silent) tells the caller to arm its own doorbell too.,
# ]
def watch(handle: str, *, program: str | None = None, conductor: bool | None = None, by: str | None = None,
          now: float | None = None, state_dir=None, describe=None, check_host: bool = True, alive=None) -> dict:
    """Register or reuse a watch, keeping the socket read from a seat's launch record."""
    now = time.time() if now is None else now
    h = str(handle or "").strip().strip("`'\"")
    if _is_session(h) and _ap(program) and conductor is not None:
        found = {"target": h, "program": _ap(program), "conductor": bool(conductor), "why": None}   # nothing to read
    else:
        found = (describe or describe_target)(h)
    target, prog = found.get("target"), _ap(program) or found.get("program")
    is_conductor = bool(found.get("conductor") if conductor is None else conductor)
    key = target if _is_session(h) else ap_core(prog)
    entry, already, reopened = _watches().register(seats().store, key=key, target=target, program=prog,
                                                   socket=found.get("socket"), conductor=is_conductor, by=by, now=now)
    if not already:
        log_event("watch", state_dir=state_dir, now=now, key=entry["key"], program=entry.get("program"),
                  target=entry.get("target"), by=by, reopened=reopened)
    running, why = keeper_alive(now)
    return {"registered": True, "already": already, "reopened": reopened, "watch": entry, "keeper": running,
            "title": "the engine", "why": found.get("why") or (None if running else why)}


def unwatch(handle: str, *, now: float | None = None, state_dir=None) -> dict:
    """Closes one watch (by key, target or program): the keeper stops looking at it; nothing else changes."""
    now = time.time() if now is None else now
    entry = _watches().close(seats().store, handle, now=now)
    log_event("unwatch", state_dir=state_dir, now=now, key=entry["key"], program=entry.get("program"),
              target=entry.get("target"))
    return entry


def watching(target: str, *, state: dict | None = None) -> dict | None:
    """The live watch the engine keeps on this session or program while its keeper runs, or None (a fork's doorbell
    then waits on its program itself, as before)."""
    if not keeper_alive()[0]:
        return None
    return _watches().find(seats().store, target)


def watch_report() -> dict:
    """The engine's watches, for `watches` and `oc.sh doorbells`: the keeper (its pass, live) and each live watch."""
    from engine.seats import health
    beat = health.keeper(seats().store) or {}
    running, why = keeper_alive()
    rows = []
    for w in _watches().live(seats().store):
        if not _watches().on_duty(w):   # a wait's mirrored row is the Switchboard's (oc.sh switchboard status)
            continue
        rows.append({**{k: w.get(k) for k in ("key", "program", "target", "state", "rings", "rang_at", "last_item",
                                              "added_at", "by", "conductor", "kind", "owner")},
                     "waiting": w.get("state") == "open" and running,
                     "claimed_by": (w["claim"].get("fork") if w.get("claim") and _claim_alive(w["claim"]) is not False
                                    else None)})
    return {"title": "the engine's keeper", "keeper": {"live": running, "why": why, "pass": beat.get("pass"),
                                                       "pid": beat.get("pid")}, "watches": rows}


def _last_words(output: str) -> str:
    """Final text as `seat wait` printed it: after its opening divider, without its closing quick result line."""
    lines = (output or "").splitlines()
    divider = next((i for i, line in enumerate(lines) if _RULE_LINE.match(line)), None)
    words = lines[divider + 1:] if divider is not None else []
    while words and not words[-1].strip():
        words.pop()
    if words and _QUICK_PIN.fullmatch(words[-1]):
        words.pop()
    return "\n".join(words)


def _sentence_excerpt(text: str, budget: int, *, leading_cut: bool = False) -> str:
    """Fit whole sentences from the visible reply; a wait tail at its cap may start inside a sentence."""
    flat = " ".join(text.split())
    if not flat or budget < 1:
        return ""
    start, end = (None if leading_cut else 0), None
    for token in _SENTENCE_TOKEN.finditer(flat):
        if token["end"] is None:
            continue
        cut = token.end()
        if cut < len(flat) and _ABBREVIATION.search(flat, 0, cut):
            continue
        if start is None:
            start = cut + 1
            continue
        if cut - start + 2 * (bool(start) + (cut < len(flat))) > budget:
            break
        end = cut
    if end is None:
        return "…"
    return ("… " if start else "") + flat[start:end] + (" …" if end < len(flat) else "")


def last_words(target: str) -> tuple[int, str]:
    """A watched session's final text and state, read once (a zero-second `seat wait`, as a stopped Conductor's
    closing message is read; an agy- seat's never by a wait: ``_agy_words``) → (its exit code, its output).
    Unreadable: (5, why)."""
    if str(target or "").startswith("agy-"):
        return _agy_words(target)
    try:
        import oc_seat
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = oc_seat.wait_any(target, 0, tail=WAIT_TAIL)
        return int(code or 0), buf.getvalue()
    except Exception as exc:  # noqa: BLE001 - the ring still goes, without its last words
        return 5, f"(its last words could not be read: {' '.join(str(exc).split())[:120]})"


def _result_not_required(card: dict) -> bool:
    value = (card.get("labels") or {}).get("result_required")
    return value is False or (isinstance(value, str) and value.strip().lower() == "false")


def _agy_words(target: str) -> tuple[int, str]:
    """An agy- seat's last words without its transcript or a wait (Neon Piece 1): its stored card (Meta's Antigravity
    adapter, select by exact id), then on a done turn (unless ``labels.result_required`` is false, e.g. a Neon
    Conductor) its attributed socket Result (``oc_agy.collection``: this execution's own Result or PARTIAL, never an
    older one) as its final text after `seat wait`'s divider; otherwise the host's reasons, and the collection's, as
    attention lines (``   - …``) and no final text. → (exit code, output)."""
    import oc_agy
    from engine.meta.feeds import HostAntigravity
    try:
        card = HostAntigravity().session(target)
        if card is None:
            return 1, f"(no Antigravity host record {target})"
        phase, reasons = str(card.get("phase") or "unknown"), [str(r) for r in card.get("reasons") or []]
        code = {"done": 0, "attention": 4, "starting": 2, "running": 2, "waiting": 2}.get(phase, 5)
        if phase == "done" and not _result_not_required(card):
            code, said = oc_agy.collection(card)
            if code == 0:
                return 0, f"{target} done · attributed Result\n{'─' * 40}\n{said}"
            reasons = [said, *reasons]
        return code, "\n".join([f"{target} {phase}"] + [f"   - {r}" for r in reasons])
    except Exception as exc:  # noqa: BLE001 - the ring still goes, without its last words
        return 5, f"(its last words could not be read: {' '.join(str(exc).split())[:120]})"


# @beacon[
#   id=oc-inbox-agent@ring_facts,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=Builds a ring's notice from the facts the keeper decided on, worded as its kind and nothing else (finished, halt, partial, question, owed, gone, attention and an error stop (failed, its error first), unreadable facts, waiting on its own background work, rested after it answered someone, stalled after Dan's or a Manager's word: the one kind said as stopped without a next step), the watched seat's socket and the Result's explicit human pointer; last words fitted at sentence boundaries after the handles. An agy- target shows as its first 12 characters, and a stop while its native writer may be live says so in the summary (the watches' LIVE_WRITER: never start a replacement). A stall names its cause; nothing here decides whether to ring (the Switchboard's watches do) or what kind a turn end is (the kind is required: no default).,
# ]
def ring_facts(watch_entry: dict, code: int, output: str, *, kind: str, facts_reader=None, cause: str | None = None,
               reasons_: list | None = None, said: str | None = None) -> dict:
    """The ring's compact notice (summary) and full text, handles before any last-words excerpt. ``kind`` is the
    watches' (``EVENT_OF``'s keys); ``said`` the words they decided a rest on."""
    target, program = watch_entry.get("target") or "?", watch_entry.get("program")
    short = target[:11] if str(target).startswith("cc-") else target[:12] if str(target).startswith("agy-") else target
    observed_final = _last_words(output)
    final = observed_final.strip()
    leading_cut = len(observed_final) >= WAIT_TAIL
    clip = lambda s, k: (lambda t: t if len(t) <= k else t[:k - 1] + "…")(" ".join(str(s or "").split()))  # noqa: E731
    reasons = list(reasons_ or []) + [line.strip()[2:] for line in (output or "").splitlines() if line.startswith("   - ")]
    conductor = bool(program and watch_entry.get("conductor"))
    seat = target
    facts = (facts_reader or (lambda *_a, **_k: {}))(program, since=watch_entry.get("opened_at"))
    if facts.get("socket") and not conductor:
        seat += f" (socket {facts['socket']})"
    card = facts.get("card") or {}
    quick, state, landed = facts.get("kind") == "quick", facts.get("state"), facts.get("landed")
    found = []
    if quick:
        found.append(f"quick_state {state or '?'}"
                     + (f", result {facts['result']}" + (f" ({landed})" if landed else "") if facts.get("result")
                        else ", no result"))
    if card.get("stale"):
        found.append("its card's Result predates this run")
    elif card.get("state"):
        found.append(f"card {card['state']}")
    found += facts.get("why") or []
    who = program or short
    subject = f"{who}'s Conductor {short}" if conductor else seat
    show_last = False
    if kind == "gone":
        missing = f"{who}: its session {short}" if conductor else seat
        summary = f"{missing} is gone" + (f" ({clip(reasons[0], 120)})" if reasons else "")
    elif kind in ("halt", "question"):
        question = facts.get("question") or card.get("text")
        summary = f"{who} halted: " + (clip(question, 200) if question else
                                       _sentence_excerpt(final, 200, leading_cut=leading_cut))
    elif kind == "partial":
        summary = f"{who} stopped with a PARTIAL in {facts['result']} ({'; '.join(found)})"
    elif kind in ("result", "owed"):
        card_text = card.get("text") or ""
        if facts.get("human"):
            card_text = _HUMAN_POINTER.sub("", card_text).strip(" ·;")
        summary = (f"{who} finished, Result ready: {facts['result']}" if facts.get("result") else
                   f"{who} finished (quick_state done, no result handle)" if quick else
                   f"{who} finished, Result ready" + (f" (card: {clip(card_text, 140)})" if card_text else "")
                   if (quick and state == "done") or card.get("state") == "done" else
                   f"{who}: its Owed changed" + (f" (card: {clip(card_text, 140)})" if card_text else ""))
    elif kind in ("attention", "failed"):   # failed: its turn ended on an error, the error its first reason
        summary = f"{seat if not conductor else who + chr(39) + 's Conductor ' + short} needs attention" + (
            f": {clip(reasons[0], 160)}" if reasons else "")
        show_last = True
    elif kind == "unreadable":
        summary = (f"{who}'s Conductor {short} stopped, and its facts could not be read ({'; '.join(found)})"
                   if conductor else f"{seat} stopped, and its socket could not be read")
        show_last = True
    elif kind == "waiting":   # idle on its own background work: a normal condition, sent only as the table says
        summary = f"{subject} is waiting on its own background work" + (f" ({clip(reasons[0], 160)})" if reasons
                                                                         else "")
    elif kind == "rested":    # it answered someone and rests, or the world explains its stop: a normal condition
        summary = f"{subject}: {said}" if said else \
            f"{subject} rested after {CAUSE_WORDS.get(cause or 'unknown', cause or 'an input')}"
    elif kind == "stalled":   # nothing changed after Dan's or a Manager's word (or an input of unknown cause), no wait
        after = CAUSE_WORDS.get(cause or "unknown", cause or "an input")
        summary = (f"{subject} stopped without a next step after {after}"
                   + (f" ({'; '.join(found)})" if found and conductor else ""))
        show_last = True
    else:                     # a kind this notice has no words for: said as the watches named it, never as a stop
        summary = f"{subject} ended a turn the engine calls {kind!r}"
        show_last = True
    human_link = f" · For the human → {facts['human']}" if facts.get("human") else ""
    live = _watches().LIVE_WRITER
    warn = f" · ⚠️ {live}" if live in reasons and kind not in ("result", "owed", "rested", "waiting") else ""
    summary = clip(summary, 300 - len(human_link) - len(warn)) + warn + human_link
    if show_last:
        label = "; last words: "
        budget = min(LAST_WORDS_EXCERPT, 300 - len(summary) - len(label))
        if excerpt := _sentence_excerpt(final, budget, leading_cut=leading_cut):
            summary += label + excerpt
    details = [f"- wait: exit {code}" + (" (needs attention)" if code == 4 else "")] + [f"- {f}" for f in found] \
        + [f"- attention: {r}" for r in reasons[:3]]
    if owed := card.get("owed"):
        details += [f"- Owed: {row}" for row in owed]
    text = (summary + "\n\n" + "\n".join(details) + (f"\n\nIts last words:\n{final[-LAST_WORDS:]}" if final else ""))
    clean_finish = (kind == "result" and code == 0 and not reasons and not facts.get("why")
                    and not facts.get("question") and (not quick or landed == "Result"))
    return {"kind": "finished" if kind in ("result", "owed") else kind, "summary": summary, "text": text,
            "facts": facts, "clean_finish": clean_finish, "last_words": final, "leading_cut": leading_cut}


# @beacon[
#   id=oc-inbox-agent@ring,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=The delivery of one ring the keeper decided (engine.switchboard.watches), its class the delivery table's for the ring's event and program (the Switchboard's verdict, else engine.seats.policy), the ring's own kind recorded beside its event (ring_kind: halt, partial, question, finished, gone …): at once, an urgent item the keeper sends to the primary on its next pass, whoever is on duty (a question ring is offered to the Desk first, engine.seats.batch._desk_first; a HALT, PARTIAL, finish, death or error stop keeps the primary's copy first); batch, the role's queue (folded into a check-in item for the same program, or held for the batch; a HALT also nudges the inbox's holder, resolved at the ring's own clock, to apply its halt bar); log only, journalled and never sent. A stop a live fork doorbell claims is written claimed (a HALT never is). A newer ring supersedes the watch's earlier stop still only held. A rest or a wait the table sends anyway (NORMAL: an unreadable table sends everything) is said as itself and is no stop: never claimed, it supersedes nothing. A program's finish sent at once clears the Manager's waited-on mark. → {n, to, summary, delivery}.,
# ]
def ring(watch_entry: dict, ring_: dict, *, now: float | None = None, state_dir=None, words=None) -> dict:
    """Deliver one ring: its notice built from the keeper's facts, its class the delivery table's (§17)."""
    from engine.seats import policy
    from engine.switchboard.watches import EVENT_OF
    now = time.time() if now is None else now
    program, key = watch_entry.get("program"), watch_entry["key"]
    event = ring_.get("event") or EVENT_OF.get(ring_.get("kind") or "", "seat.stalled")
    cls, why = ring_.get("class"), ring_.get("why_class")
    if cls not in policy.CLASSES:
        verdict = policy.classify(event, program=program, store=seats().store)
        cls, why = verdict.cls, verdict.why
    code, output = (words or last_words)(watch_entry.get("target")) if watch_entry.get("target") else (5, "")
    facts = ring_facts(watch_entry, code, output, facts_reader=lambda *_a, **_k: ring_.get("facts") or {},
                       kind=ring_["kind"], cause=ring_.get("cause"), reasons_=ring_.get("reasons"),
                       said=ring_.get("said"))
    summary = " ".join(str(facts["summary"] or "").split())
    if cls == policy.LOG_ONLY:   # the table logs it: journalled (the Switchboard's event, this line), never sent
        log_event("logged", state_dir=state_dir, now=now, key=key, program=program, kind=facts["kind"],
                  event_kind=event, summary=summary, why=why, target=watch_entry.get("target"))
        return {"n": None, "to": "log", "summary": summary, "delivery": cls}
    stop = facts["kind"] not in NORMAL                # a rest or a wait the table sends is no stop: it is never
    claimable = stop and facts["kind"] not in NEEDS_LOOK   # claimed and supersedes nothing; a HALT stays the inbox's
    fresh = _watches().find(seats().store, key) or watch_entry
    alive = _claim_alive(fresh.get("claim"))         # False when the watch has no claim
    claimed = claimable and alive is not False
    gone = None if alive is not False else (fresh.get("claim") or fresh.get("claim_lapsed"))
    on_duty = seats().resolve("manager", inbox_health=seats().health(ROLE, now=now).state).role   # at this ring's clock
    if claimable and (gone or {}).get("receipt"):   # its fork's report never reached the Manager
        summary += f" · its fork's receipt {gone['receipt']} (that doorbell ended before this stop)"
    at_once = cls == policy.AT_ONCE
    folded = None
    if not at_once and on_duty == "inbox" and program and facts["kind"] != "finished" and not claimed:
        state = load(state_dir)
        sent = _sent(state)
        folded = next((i for i in open_items(state) if i.get("sender_kind") == "checkin" and i["n"] not in sent
                       and ap_core(i.get("program")) == ap_core(program)), None)
    if folded:
        n = folded["n"]
        with transaction(state_dir) as st:
            item = st["items"][str(n)]
            item["summary"] = f"{item.get('summary') or ''} · Doorbell: {facts['summary']}".strip(" ·")
            item["text"] = f"{item.get('text') or ''}\n\nDoorbell: {facts['text']}".strip()
        log_event("merged", state_dir=state_dir, now=now, n=n, program=program, by="doorbell", summary=facts["summary"])
        return {"n": n, "to": "inbox (folded)", "summary": summary, "delivery": cls}
    holder = seats().holder(ROLE)
    n = admit(session=holder.session if holder else "-", sender="doorbell", sender_kind="doorbell", program=program,
              reply=f'oc.sh steer "{program}"' if program else None, sid=None, verb="rings", under=None,
              text=facts["text"], now=now, state_dir=state_dir)
    arrived(n, conversation=watch_entry.get("target"), now=now, state_dir=state_dir)
    previous = watch_entry.get("last_item")
    with transaction(state_dir) as state:
        item = _item(state, n)
        item.update(clean_finish=facts["clean_finish"], watch=key, kinds=[event], ring_kind=facts["kind"],
                    delivery_class=cls, delivery_why=why)   # ring_kind: a question ring is the Desk's first
        old = (state.get("items") or {}).get(str(previous)) if previous and stop else None
        if (old and old.get("sender_kind") == "doorbell" and old.get("state") in ("held", CLAIMED)
                and not _ever_out(state, int(previous))):
            old.update(state="done", settled_at=now, note=f"superseded by {TOKEN}{n}: its program's newer state")
    taken, to = False, "the primary, at once" if at_once else "inbox"
    if claimed:   # one transaction: the item is never `held` (batchable) while its claimant lives
        with transaction(state_dir) as state:
            claim = (_watches().find(seats().store, key) or {}).get("claim")
            if claim and _claim_alive(claim) is not False:
                _item(state, n).update(state=CLAIMED, summary=summary, held_at=now, claim=dict(claim))
                taken, to = True, f"fork {claim.get('fork')}'s doorbell"
        if taken:
            log_event(CLAIMED, state_dir=state_dir, now=now, n=n, summary=summary, fork=claim.get("fork"))
    if not taken:
        hold(n, summary, now=now, state_dir=state_dir, wake=False)   # urgent when the table sends it at once
        late = (_watches().find(seats().store, key) or {}).get("claim") if claimable else None
        if late and _claim_alive(late) is not False:     # claimed while this stop was being written: never batched
            with transaction(state_dir) as state:
                item = (state.get("items") or {}).get(str(n)) or {}
                if item.get("state") in ("held", "urgent") and not _ever_out(state, n):
                    item.update(state=CLAIMED, claim=dict(late))
                    to = f"fork {late.get('fork')}'s doorbell"
        if facts["kind"] in NEEDS_LOOK and not at_once and on_duty == "inbox" and holder is not None:
            from engine.msg import Mail
            with contextlib.suppress(Exception):   # the item is held either way; the batch carries it
                s = seats()
                Mail.ensure(s.store)
                mail = getattr(s, "mail", None) or Mail(s.store, s)
                mail.require_live()
                mail.send(
                    key=f"halt:{n}", kind="notice", when="now",
                    sender="engine", recipient="role:inbox", program=program,
                    body=(f"{TOKEN}{n} is a HALT ({summary[:200]}): apply the halt bar ([ap:Z08PJ3]). "
                          f"Clearly answered: `oc.sh inbox_agent rule {n} --file F`, F your ruling in "
                          "a file you wrote. Otherwise leave it held: it rides the batch (the delivery "
                          "table sends a HALT at once only for a program Dan waits on or a critical one)."),
                    authority="system", sender_actor="engine", sender_class="system",
                    author_kind="system_notice", policy_kinds=("halt",), wake_landed=False,
                )
    finish = ring_.get("kind") == "result" or "result" in (ring_.get("changes") or [])
    if at_once and finish and program and policy.clear(seats().store, program, by=f"{TOKEN}{n}, its finish sent at once",
                                                       now=now):
        log_event("unwaited", state_dir=state_dir, now=now, n=n, program=program, to=to)
    return {"n": n, "to": to, "summary": summary, "delivery": cls}


# @beacon[
#   id=oc-inbox-agent@claim,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=A fork's doorbell (oc_seat.fork_wait waiting for the one quick program it launched) claims a watched program's next stop while the engine's keeper runs (it is the one detector); the claim on the watch's row records the doorbell's process and its own call (oc_call_receipt.own_call). The keeper still detects the stop and ring writes it `claimed`, which no batch takes. A rung stop still held and never batched is claimed at once; a newer claim replaces an older one (a re-armed doorbell). A HALT is never claimed: the halt bar stays the inbox's. A refused claim says why: the doorbell then rings as before.,
# ]
def claim(handle: str, *, fork: str, call: dict | None = None, program: str | None = None,
          receipt: str | None = None, pid: int | None = None, now: float | None = None, state_dir=None) -> dict:
    """→ {claimed, key, title, item (a rung stop claimed for it now), previous (the claim it replaced), why}."""
    now = time.time() if now is None else now
    pid = os.getpid() if pid is None else pid
    running, why = keeper_alive(now)
    if not running:
        return {"claimed": False, "why": why, "title": "the engine"}
    # "by": "forklift" is the stored claim value (any fork's doorbell since F1); kept so in-flight claims read as before.
    mine = {"by": "forklift", "fork": fork, "receipt": receipt, "pid": pid, "witness": _witness(pid), "at": now,
            "call": call}
    w, previous = _watches().set_claim(seats().store, handle, mine, program=program)
    if w is None:
        return {"claimed": False, "why": "the engine keeps no watch on it", "title": "the engine"}
    held = None
    if w["state"] == "rang" and w.get("kind") not in NEEDS_LOOK and w.get("last_item"):
        with transaction(state_dir) as state:
            item = (state.get("items") or {}).get(str(w["last_item"]))
            if (item and item.get("sender_kind") == "doorbell" and item.get("state") in ("held", CLAIMED)
                    and not _ever_out(state, item["n"])):
                item.update(state=CLAIMED, claim=dict(mine))
                held = item["n"]
    log_event("claim", state_dir=state_dir, now=now, key=w["key"], fork=fork, receipt=receipt, item=held,
              replaced=(previous or {}).get("fork"), call=call, program=w.get("program"), target=w.get("target"))
    return {"claimed": True, "key": w["key"], "title": "the engine", "item": held, "previous": previous}


def claimed(key: str, *, pid: int | None = None, state_dir=None) -> dict:
    """The claimant's look at its watch (a read) → {state, watch, item}: waiting (open, or a HALT the inbox holds),
    ready (its stop, claimed for this claimant: take it), lost (a newer doorbell claimed it), gone (the watch closed),
    or theirs (its stop is already the Manager on duty's: batched, folded, delivered, or rung before any claim)."""
    pid = os.getpid() if pid is None else pid
    w = _watches().find(seats().store, key)
    if not w:
        return {"state": "gone", "watch": w, "item": None}
    if (w.get("claim") or {}).get("pid") != pid:
        return {"state": "lost", "watch": w, "item": None}
    if w["state"] == "open":
        return {"state": "waiting", "watch": w, "item": None}
    item = (load(state_dir).get("items") or {}).get(str(w.get("last_item")))
    if item and (item.get("claim") or {}).get("pid") == pid and item.get("state") == CLAIMED:
        return {"state": "ready", "watch": w, "item": item}
    return {"state": "waiting" if w.get("kind") in NEEDS_LOOK else "theirs", "watch": w, "item": item}


# @beacon[
#   id=oc-inbox-agent@begin_delivery,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=The claimant takes its stop to print it: item N, still claimed by this very process and never in a batch, becomes `delivering` with the claim (its call identity), then the watch row's claim ends. Not done: only settle_claims settles it, on the call's Manager-side receipt; delivered_printed records that the whole report was written to the call's output first.,
# ]
def begin_delivery(key: str, n: int, *, fork: str, pid: int | None = None, now: float | None = None,
                   state_dir=None) -> dict | None:
    """→ the item, now `delivering`; None when it is no longer this claimant's to take."""
    now = time.time() if now is None else now
    pid = os.getpid() if pid is None else pid
    with transaction(state_dir) as state:
        item = (state.get("items") or {}).get(str(n))
        if (not item or item.get("state") != CLAIMED or (item.get("claim") or {}).get("pid") != pid
                or _ever_out(state, n)):
            return None
        item.update(state=DELIVERING, delivery={**item.pop("claim"), "fork": fork, "started_at": now})
        out = dict(item)
    _watches().drop_claim(seats().store, key, pid)
    log_event(DELIVERING, state_dir=state_dir, now=now, n=n, key=key, fork=fork, program=out.get("program"),
              call=out["delivery"].get("call"))
    return out


def delivered_printed(n: int, *, pid: int | None = None, now: float | None = None, state_dir=None) -> bool:
    """The claimant has written its whole report (the stop included) to its own output, flushed: recorded, so a
    receipt for its call settles the stop. False when item N is not this process's delivery."""
    now = time.time() if now is None else now
    pid = os.getpid() if pid is None else pid
    with transaction(state_dir) as state:
        item = (state.get("items") or {}).get(str(n))
        if not item or item.get("state") != DELIVERING or (item.get("delivery") or {}).get("pid") != pid:
            return False
        item["delivery"]["printed_at"] = now
    log_event("printed", state_dir=state_dir, now=now, n=n)
    return True


def _to_batch(state: dict, item: dict, now: float, why: str) -> None:
    """A stop held for a fork's doorbell returns to the batch: `held` again, its summary naming the fork's receipt and
    why the doorbell did not bring it."""
    gone = item.pop("claim", None) or item.get("delivery") or {}
    item.update(state="held", returned_at=now, returned_why=why, held_at=item.get("held_at") or now)
    if gone.get("receipt"):
        item["summary"] = (f"{item.get('summary') or ''} · its fork's receipt {gone['receipt']} ({why})").strip(" ·")


def release(key: str, *, pid: int | None = None, now: float | None = None, state_dir=None) -> dict:
    """The claimant ends without taking its stop (its --max, a handover, not the primary, an error): its claim leaves
    the watch, and a stop it had claimed returns to the batch, which the keeper sends → {released, item}. A stop it
    already took (`delivering`) is settle_claims' to settle or return."""
    now = time.time() if now is None else now
    pid = os.getpid() if pid is None else pid
    released = _watches().drop_claim(seats().store, key, pid)
    w = _watches().find(seats().store, key) or {}
    held = None
    with transaction(state_dir) as state:
        item = (state.get("items") or {}).get(str(w.get("last_item"))) or {}
        if (item.get("claim") or {}).get("pid") == pid and item.get("state") == CLAIMED:
            _to_batch(state, item, now, "its doorbell let go of it")
            held = item["n"]
    if released or held:
        log_event("unclaim", state_dir=state_dir, now=now, key=key, item=held)
    return {"released": released, "item": held}


def _receipt(call: dict, **kw) -> dict:
    import oc_call_receipt
    return oc_call_receipt.receipt(call, **kw)


def stop_marker(n: int) -> str:
    """The text that opens and closes a fork doorbell's report of stop N (oc_seat.inbox_claim_wait): its
    receipt is this text in the Manager's conversation, never a bare completion notice."""
    return f"its program stopped ({TOKEN}{n})"


# @beacon[
#   id=oc-inbox-agent@settle_claims,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=The delivery contract's settler, run by the keeper's Switchboard step every pass and by the tick: a claimed stop whose doorbell is gone returns to the batch (its watch row's claim lapses); a delivering stop is settled done only on its call's Manager-side receipt (oc_call_receipt) after the whole report was printed, returned to the batch when the receipt is lost (or arrived without the printed report), and otherwise left waiting; while its call still runs nothing is settled or returned; pending or unreadable past RECEIPT_WAIT after the call ended rides the batch (a late notice can then duplicate it, never lose it). Session-agnostic: the queue and the watches are the role's and the Manager on duty's.,
# ]
def settle_claims(*, state_dir=None, now: float | None = None, receipt=None, alive=None) -> dict:
    """→ {lapsed, settled, returned, waiting}: item numbers returned to the batch from `claimed`, settled done on a
    receipt, returned from `delivering`, and still waiting on a receipt. `receipt`(call, ended_for=, now=) and
    `alive`(process entry) replace oc_call_receipt.receipt and the pid-and-witness check (tests)."""
    now = time.time() if now is None else now
    reader, alive = receipt or _receipt, alive or _claim_alive
    _watches().lapse_claims(seats().store, alive)
    items = load(state_dir).get("items") or {}
    lapse = [i["n"] for i in items.values() if i.get("state") == CLAIMED and alive(i.get("claim")) is False]
    verdicts = {}
    for i in items.values():
        d = i.get("delivery") or {}
        if i.get("state") != DELIVERING or alive(d) is not False:
            continue      # its call still runs (or cannot be told): never settled, never returned
        ended = d.get("ended_seen_at") or now
        verdicts[i["n"]] = (reader(d.get("call") or {}, ended_for=now - ended, now=now, marker=stop_marker(i["n"])),
                            ended)
    out = {"lapsed": [], "settled": [], "returned": [], "waiting": []}
    if not (lapse or verdicts):
        return out
    with transaction(state_dir) as st:
        for n in lapse:
            item = (st.get("items") or {}).get(str(n)) or {}
            if item.get("state") == CLAIMED and alive(item.get("claim")) is False:
                _to_batch(st, item, now, "that doorbell ended before this stop")
                out["lapsed"].append(n)
        for n, (seen, ended) in verdicts.items():
            item = (st.get("items") or {}).get(str(n)) or {}
            d = item.get("delivery") or {}
            if item.get("state") != DELIVERING or alive(d) is not False:
                continue
            d.setdefault("ended_seen_at", ended)
            d["last_look"] = {"at": now, "verdict": seen["verdict"], "why": seen["why"]}
            if seen["verdict"] == "received" and d.get("printed_at"):
                item.update(state="done", settled_at=now, delivered_by=d.get("fork"), receipt=seen.get("evidence"),
                            note=f"delivered with its fork's report by {d.get('fork')}'s doorbell; its notice "
                                 "is in the Manager's conversation")
                out["settled"].append(n)
            elif seen["verdict"] in ("received", "lost") or now - ended >= RECEIPT_WAIT:
                why = ("its report reached the Manager unfinished" if seen["verdict"] == "received"
                       else f"its doorbell's notice never reached the Manager: {seen['why']}"
                       if seen["verdict"] == "lost" else f"no receipt {int(RECEIPT_WAIT // 60)} min after its "
                       f"doorbell ended: {seen['why']}")
                _to_batch(st, item, now, why)
                out["returned"].append(n)
            else:
                out["waiting"].append(n)
    for n in out["lapsed"]:
        log_event("claim lapsed", state_dir=state_dir, now=now, n=n)
    for n in out["settled"]:
        item = (load(state_dir).get("items") or {}).get(str(n)) or {}
        log_event("delivered", state_dir=state_dir, now=now, n=n, fork=item.get("delivered_by"),
                  receipt=item.get("receipt"), program=item.get("program"))
    for n in out["returned"]:
        item = (load(state_dir).get("items") or {}).get(str(n)) or {}
        log_event("returned", state_dir=state_dir, now=now, n=n, why=item.get("returned_why"))
    return out


# ----------------------------------------------------------------------------- reading the history

def since_of(text: str | None) -> float | None:
    if not text:
        return None
    return time.time() - duration(text)


def render_event(e: dict) -> str:
    t = hhmm(e.get("at") or 0)
    ev = e.get("event")
    clip = lambda s, k=140: (" ".join(str(s or "").split()))[:k]  # noqa: E731
    if ev == "in":
        return f"{t} {TOKEN}{e.get('n')} in · {e.get('sender')} · {clip(e.get('text'))}"
    if ev == "held":
        return f"{t} ⏸ {e.get('n')} held for the next batch · {clip(e.get('summary'))}"
    if ev == "urgent":
        where = "at once, to the Desk first" if e.get("desk_first") else "straight to the primary"
        return f"{t} ⚡ {e.get('n')} {where} · {clip(e.get('summary'))}"
    if ev == "logged":
        what = e.get("event_kind") or "/".join(e.get("kinds") or []) or "a message"
        return (f"{t} · {e.get('program') or e.get('target') or e.get('sender')} {what}: logged only, never sent (the "
                f"delivery table) · {clip(e.get('summary'))}")
    if ev == "unwaited":
        return f"{t} ⏳ {e.get('program')}: Dan's wait on it ends: its finish went at once ({TOKEN}{e.get('n')})"
    if ev in ("wait-on", "wait-off"):
        return (f"{t} ⏳ {e.get('program')}: " + ("Dan is waiting on it: its finish, HALT, death or error stop goes at "
                                                 "once, its question to the Desk first" if ev == "wait-on" else
                                                 "no longer waited on")
                + (f" · by {e['by']}" if e.get("by") else ""))
    if ev == "done":
        return f"{t} ✓ {e.get('n')} settled, no reply · {clip(e.get('note'))}"
    if ev == "replied":
        return f"{t} ↩ {e.get('n')} answered by the inbox → {e.get('to')} · {clip(e.get('text'))}"
    if ev == "ruled":
        return (f"{t} ⚖️ {e.get('n')} ruled by the inbox, under {e.get('under')} → {e.get('to')} · {clip(e.get('text'))}"
                + ("" if e.get("rc") == 0 else f" · FAILED (exit {e.get('rc')})"))
    if ev == "composed":
        items = ", ".join(map(str, e.get("items") or []))
        return f"{t} 📦 {e.get('batch')} composed{' (urgent)' if e.get('urgent') else ''} · items {items}"
    if ev == "desk":
        who = e.get("label") or "Desk"
        state = e.get("state") or "?"
        bits = [f"{e.get('batch')} → {who} · {state}"]
        if e.get("items"):
            bits.append(f"items {', '.join(map(str, e['items']))}")
        if e.get("left"):
            bits.append(f"left {', '.join(map(str, e['left']))}")
        if e.get("run"):
            bits.append(str(e["run"]))
        return f"{t} ⚖️ " + " · ".join(bits)
    if ev == "desk-note":
        return f"{t} ⚖️ {e.get('batch')} desk-note · {clip(e.get('text'))}"
    if ev == "start":
        return (f"{t} ▶ started {e.get('title') or e.get('session') or '?'}"
                + (f" · {e['agent']}" if e.get("agent") else "")
                + (f" · page {e['page']}" if e.get("page") else ""))
    if ev == "stop":
        return f"{t} ■ stood down {e.get('session') or '?'}"
    if ev == "expired":
        return f"{t} ⚠️ {e.get('batch')} expired · {clip(e.get('why') or e.get('verdict'))}"
    if ev == "batched":
        return f"{t} 📦 {e.get('batch')} → {e.get('to')} · items {', '.join(map(str, e.get('items') or []))}"
    if ev == "answered":
        return f"{t} 💬 {e.get('batch')} answered by the primary · {e.get('lines')} line(s)"
    if ev == "relayed":
        failure = ""
        if e.get("rc") != 0:
            failure = f" · FAILED (exit {e.get('rc')})"
            if e.get("output"):
                failure += f" · {clip(e['output'].splitlines()[-1], 320)}"
        return (f"{t} ➜ {e.get('batch')} → {e.get('target')} · {e.get('kind')}"
                f"{' under ' + e['under'] if e.get('under') else ''} · {clip(e.get('text'))}"
                f"{' · the primary adds: ' + clip(e['adds']) if e.get('adds') else ''}{failure}")
    if ev == "noted":
        return f"{t} ✓ {e.get('n')} noted by the primary ({e.get('batch')})"
    if ev in ("asked-again", "unanswered", "unsent"):
        return f"{t} ⚠️ {e.get('batch')} {ev}"
    if ev == "known":
        return f"{t} 🔭 known at the check-in's baseline, never batched · {e.get('key')} · {clip(e.get('text'))}"
    if ev == "watch":
        return (f"{t} 🔔 watching {e.get('program') or e.get('target')}"
                f"{' (' + str(e.get('target')) + ')' if e.get('program') and e.get('target') else ''}"
                f"{' · by ' + str(e.get('by')) if e.get('by') else ''}{' · again' if e.get('reopened') else ''}")
    if ev == "unwatch":
        return f"{t} 🔕 no longer watching {e.get('program') or e.get('target')}"
    if ev == "rang":
        return (f"{t} 🔔 {e.get('n')} rang · {e.get('kind')} · {clip(e.get('summary'))}"
                + (" · folded into the check-in's item" if e.get("merged") else ""))
    if ev == "rewatch":
        return (f"{t} 🔔 watching {e.get('program') or e.get('target')} again: new input"
                + (f" · {e.get('superseded')} superseded" if e.get("superseded") else ""))
    if ev == "handover":
        return f"{t} 🔁 {e.get('program')} handed over · {e.get('previous')} → {e.get('target')}"
    if ev == "claim":
        return (f"{t} 🚜 fork {e.get('fork')}'s doorbell claims the stop of {e.get('program') or e.get('target')}"
                + (f" · {TOKEN}{e['item']} already rung" if e.get("item") else "")
                + (f" · replacing {e['replaced']}'s" if e.get("replaced") else ""))
    if ev == CLAIMED:
        return f"{t} 🚜 {e.get('n')} claimed for fork {e.get('fork')}'s doorbell · {clip(e.get('summary'))}"
    if ev == DELIVERING:
        return f"{t} 🚜 {e.get('n')} taken by fork {e.get('fork')}'s doorbell · settled on its Manager-side receipt"
    if ev == "printed":
        return f"{t} 🚜 {e.get('n')}: the doorbell's whole report is in its output"
    if ev == "delivered":
        evidence = e.get("receipt") or {}
        return (f"{t} 🚜 {e.get('n')} delivered to the Manager by fork {e.get('fork')}'s doorbell"
                + (f" · receipt {evidence.get('record') or 'message'} {evidence.get('uuid') or evidence.get('message')}"
                   if evidence else ""))
    if ev == "returned":
        return f"{t} 🚜 {e.get('n')} returns to the batch · {clip(e.get('why'))}"
    if ev == "unclaim":
        return f"{t} 🚜 a fork's doorbell let go of {e.get('key')}" + (
            f" · {TOKEN}{e['item']} waits for the batch" if e.get("item") else "")
    if ev == "claim lapsed":
        return f"{t} 🚜 {e.get('n')}: the fork's doorbell that claimed it is gone · it waits for the batch"
    if ev == "merged":
        return (f"{t} 🔗 {e.get('n')} one stop, one item · "
                + (f"check-in finding {e.get('key')} is the doorbell's item" if e.get("by") == "check-in" else
                   f"the doorbell's ring folded into the check-in's item · {clip(e.get('summary'))}"))
    return f"{t} · {ev} · {clip(json.dumps({k: v for k, v in e.items() if k not in ('at', 'event')}))}"


# Program Core's records that this log never shows (they are read by meta changes and the state machine, never news for
# the Manager): a pause's record (U03), the coarse lifecycle facts (U05, [ap:E7O4O0] §3.3), a session's context figure
# change (P3b, [ap:CTTBDO] §6.6.3), the hold step's (E1.5) and W4-E's follower notifications (a program's summary bundle
# changed; a program Conductor tenure opened or ended; a tracked session's displayed phase or busy bit moved without a
# start or a new input)
RECORD_ONLY = ("pause.changed", "session.closed", "session.captured", "session.forgotten", "session.context",
               "hold.admitted", "hold.released", "hold.refused", "hold.orphaned",
               "program.changed", "tenure.changed", "session.changed",
               "prog.pause_changed", "prog.config_changed",
               "mark.changed", "mark.note_changed", "mark.view_changed", "mark.tag_def_changed", "mark.meta_changed",
               "relay.series_changed", "relay.leg_changed", "relay.piece_check_changed", "relay.audit_changed",
               "prog.card_changed", "prog.owed_changed", "prog.report_changed", "prog.row_changed",
               "fork.reported", "seats.item_admitted")
DEFAULT_LOG_SINCE = "6h"
DEFAULT_LOG_LIMIT = 50
# High-volume Program Core / Switchboard journal kinds omitted from default `inbox_agent log` so recent inbox activity
# and watch outcomes fit in a screen; `-v` / `--verbose` includes them when diagnosing why a watch did or did not ring.
VERBOSE_JOURNAL = ("seat.started", "seat.ended", "steer.arrived", "seat.waiting",
                   "leg.changed", "conductor.seated", "action.done", "commitment.changed", "timer.fired")


def _is_heartbeat(e: dict) -> bool:
    """Switchboard's 5-second return_clock tick: pure heartbeat noise, always dropped from inbox_agent log."""
    return e.get("event") == "timer.fired" and (e.get("rule") or e.get("key")) == "return_clock"


def _log_events(events: list[dict], *, verbose: bool = False) -> list[dict]:
    """Filter merged log events for `inbox_agent log`: always drop RECORD_ONLY and return_clock heartbeats;
    omit high-volume low-level engine journal kinds unless verbose=True."""
    kept = []
    for e in events:
        if e.get("journal"):
            ev = e.get("event")
            if ev in RECORD_ONLY or _is_heartbeat(e):
                continue
            if not verbose and ev in VERBOSE_JOURNAL:
                continue
            if render_journal(e) is None:
                continue
        kept.append(e)
    return kept


def render_journal(e: dict) -> str | None:
    """One journal event (engine_events) as a log line, or None for a kind this log does not show (``RECORD_ONLY``
    among them)."""
    t = hhmm(e.get("at") or 0)
    clip = lambda s, k=140: " ".join(str(s or "").split())[:k]
    ev, who = e.get("event"), e.get("program") or e.get("target") or e.get("key")
    if ev in RECORD_ONLY:
        return None
    if ev == "seats.item_arrived":
        return f"{t} {TOKEN}{e.get('n')} in · {e.get('sender')} · {clip(e.get('text'))}"
    if ev == "seats.item_undelivered":
        return (f"{t} ⚠️ {TOKEN}{e.get('n')} undelivered ({e.get('mail_state')}) "
                f"· M-{e.get('mail_id')} · {clip(e.get('reason'))}")
    if ev == "seats.reconcile_applied":
        return (f"{t} inbox reconcile · {e.get('by')} · {e.get('counts')} "
                f"· plan {str(e.get('plan_sha256') or '')[:12]}")
    cause = CAUSE_WORDS.get(e.get("cause") or "", e.get("cause") or "?")
    if ev == "steer.arrived":
        sender = " ".join(str(x) for x in (e.get("stamp_kind"), e.get("sender_kind")) if x)
        return f"{t} ↘ {who} took new input · {cause}" + (f" ({sender})" if sender else "")
    if (ev in ("socket.landed", "seat.halted", "seat.gone", "seat.failed", "seat.stalled")
            and e.get("delivery") != "log only"):
        return (f"{t} 🔔 {who} rang · {ev} · {' '.join(str(e.get('summary') or '').split())[:140]}"
                + (f" → {e['to']}" if e.get("to") else "") + (f" · {TOKEN}{e['item']}" if e.get("item") else "")
                + (f" · {e['delivery']}" if e.get("delivery") else "") + f" · after {cause}")
    if ev in ("socket.landed", "seat.halted", "seat.gone", "seat.failed", "seat.stalled", "seat.rested",
              "seat.waiting"):
        return f"{t} · {who} {ev}: logged, not rung · {' '.join(str(e.get('said') or '').split())[:140]}"
    session = e.get("target") or "?"
    if ev == "seat.started":   # Meta's observations (unit 2's spec [ap:VXED27] §7): one line per kind
        return (f"{t} ⊕ {who} · {session} seen ({e.get('place') or '?'}"
                + (f", {e['role']}" if e.get("role") else "") + ")" + (f" on {e['key']}" if e.get("key") else ""))
    if ev == "seat.ended":
        return f"{t} ⏹ {who} · {session} turn ended · {e.get('phase') or '?'}"
    if ev == "leg.changed":
        return (f"{t} ⚖️ {who} · {e.get('key') or '?'} {e.get('previous') or 'new'} → {e.get('status') or '?'}"
                + (f" · {' '.join(str(e['heading']).split())[:80]}" if e.get("heading") else ""))
    if ev == "conductor.seated":
        return f"{t} 🎛️ {who} seated Conductor {e.get('key') or '?'} ({session})"
    if ev == "conductor.gone":
        return f"{t} ⚠️ {who} has no live Conductor ({session} · {e.get('cause') or '?'})"
    if ev == "timer.fired":    # the Switchboard's decisions (§7); return_clock ticks every 5 s (heartbeat, dropped)
        if _is_heartbeat(e):
            return None
        return f"{t} ⏰ {who} · timer {e.get('rule') or e.get('key') or '?'} came due"
    if ev == "commitment.changed":
        return (f"{t} 📌 {who} · {e.get('key') or '?'} {e.get('state') or '?'}"
                + (f" · {' '.join(str(e['reason']).split())[:100]}" if e.get("reason") else ""))
    if ev == "action.done":
        return (f"{t} ▶️ {who} · {e.get('action') or '?'} {e.get('outcome') or ''}".rstrip()
                + (f" → {e['to']}" if e.get("to") else "") + (" (would have)" if e.get("would") else ""))
    return None


# @beacon[
#   id=oc-inbox-agent@render_log,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=Renders merged inbox and watch history grouped by UTC day, dropping RECORD_ONLY rows and return_clock heartbeats (and omitting high-volume engine journal lines unless verbose=True), capping to the newest limit rows via oc_common.cap_list(tail=True) with a trailing +N more line when truncated.,
# ]
def render_log(
    events: list[dict],
    *,
    limit: int | None = None,
    verbose: bool = False,
    flag: str = "--all",
) -> str:
    from oc_common import cap_list

    rows: list[tuple[dict, str]] = []
    for e in _log_events(events, verbose=verbose):
        rendered = render_journal(e) if e.get("journal") else render_event(e)
        if rendered is not None:
            rows.append((e, rendered))
    if not rows:
        return "(no inbox history yet)"
    shown, more = cap_list(rows, limit, flag=flag, noun="events", tail=True)
    out, day = [], None
    for e, rendered in shown:
        d = datetime.fromtimestamp(e.get("at") or 0, timezone.utc).strftime("%Y-%m-%d")
        if d != day:
            out.append(f"## {d} (UTC)")
            day = d
        out.append(rendered)
    if more:
        out.append(more)
    return "\n".join(out)


def _failed(e: dict) -> bool:
    """One event that names a failure: a nonzero exit (a relay or a ruling that failed), one of FAILED_EVENTS, or a
    Mail message that came back returned or uncertain."""
    if e.get("rc") not in (None, 0) or e.get("event") in FAILED_EVENTS:
        return True
    ev, state = str(e.get("event") or ""), str(e.get("state") or "")
    return ev in ("mail.returned", "mail.uncertain") or (
        ev in ("mail.resolved", "mail.delivered") and state in ("returned", "uncertain"))


def _mail_line(e: dict) -> str:
    """One Mail event as a digest line: the message's key (M-3), its kind and state, and the summary that carries its
    reason — a returned or uncertain message is read by name, never as a count alone."""
    key, kind, state = str(e.get("key") or "?"), str(e.get("event") or "?"), str(e.get("state") or "")
    head = f"{key} {kind}" + (f" · {state}" if state else "")
    summary = " ".join(str(e.get("summary") or "").split())
    return f"{hhmm(e.get('at') or 0)} {head}" + (f" · {summary}" if summary and summary not in head else "")


def _fingerprint(path: Path) -> tuple[str | None, int]:
    """A file's sha256 hex digest and its size, streamed in chunks (a pre-cutover log.jsonl is only ever read)."""
    try:
        summed, size = hashlib.sha256(), 0
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                summed.update(chunk)
                size += len(chunk)
        return summed.hexdigest(), size
    except OSError:
        return None, 0


# @beacon[
#   id=oc-inbox-agent@render_digest,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=The day's published log page body (publish): the authored digest [ap:LIXS1L] writes to Workflowy instead of the copied history — the day's event counts, every failure by name (render_journal/render_event/_mail_line lines, capped at DIGEST_FAILURES), the open items now, and the engine store path the permanent record lives in (engine_events + msg_messages, `oc.sh inbox_agent log --since 0 --all`), with one read-only note naming a pre-cutover log.jsonl and its sha256 only when that file is still on disk.,
# ]
def render_digest(day: str, events: list[dict], *, state_dir=None, open_now: int | None = None) -> str:
    """What [ap:LIXS1L] keeps of a day's log: what was learned from it (counts, and every failure by name), plus the
    engine store the permanent record lives in. The whole day remains one ``oc.sh inbox_agent log --since 0 --all``
    away; ``--batch B0141`` prints one batch whole."""
    counts: dict[str, int] = {}
    for e in events:
        kind = str(e.get("event") or "?")
        counts[kind] = counts.get(kind, 0) + 1
    what = " · ".join(f"{kind} {n}" for kind, n in counts.items()) or "no events yet"
    lines = [f"## {day} (UTC) · {len(events)} event{'' if len(events) == 1 else 's'}", "", what, ""]
    failures = [line for line in ((_mail_line(e) if str(e.get("event") or "").startswith("mail.")
                                   else render_journal(e) if e.get("journal") else render_event(e))
                                  for e in events if _failed(e)) if line]
    lines.append(f"Failures ({len(failures)}):" if failures else "Failures: none.")
    lines += [f"- {line}" for line in failures[:DIGEST_FAILURES]]
    if len(failures) > DIGEST_FAILURES:
        lines.append(f"- …and {len(failures) - DIGEST_FAILURES} more, in the log")
    if open_now is not None:
        lines += ["", f"Open items now: {open_now} (`oc.sh inbox_agent queue` lists them)."]
    from engine.store import FILE_NAME
    try:
        store_path = seats().store.path
    except Exception:  # noqa: BLE001 — a store not yet built still names the authority the record belongs in
        store_path = None
    last_part = f" · last event {hhmm(events[-1]['at'])} UTC" if events else ""
    lines += ["", f"{FILE_NAME}: {store_path} · engine_events + msg_messages · "
                  f"`oc.sh inbox_agent log --since 0 --all`{last_part}"]
    hist = _dir(state_dir) / "log.jsonl"
    if hist.is_file():   # read-only history: named only when it is already there
        sha, size = _fingerprint(hist)
        if sha:
            lines.append(f"pre-cutover log.jsonl (read-only history): {hist} · sha256 {sha} · {size:,} bytes")
    return "\n".join(lines)


def _batch_replies(batch_id: str) -> list[dict]:
    """The live answers W2-B's seats_batch_replies records for one batch, each with its Mail message's body and state
    (msg_messages); [] when the store, or either joined table, is not there."""
    try:
        store = seats().store
        names = {row["name"] for row in store.read("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {"seats_batch_replies", "msg_messages"} <= names:
            return []
        rows = store.read(
            "SELECT r.item_id, r.reply_state, r.answer_kind, r.message_id, r.settled_at, m.body, m.state AS mail_state "
            "FROM seats_batch_replies r LEFT JOIN msg_messages m ON m.id = r.message_id "
            "WHERE r.batch_id = ? ORDER BY r.item_id", (batch_id,))
        return [{k: row[k] for k in row.keys()} for row in rows]
    except Exception:  # noqa: BLE001 — a store without the joined tables has no live replies to show
        return []


def render_batch(batch_id: str, *, state_dir=None) -> str:
    """One batch whole, from the store (its row, while housekeeping keeps it) and the journal (its events, and a
    pre-cutover log.jsonl read-only): its text, when it was composed, sent (to whom) and answered, the reply's lines,
    every relay, and the live Mail answers W2-B's seats_batch_replies records for it."""
    batch_id = batch_id.strip().upper()
    row = (load(state_dir).get("batches") or {}).get(batch_id) or {}
    events = [e for e in read_log(state_dir, journal=False) if e.get("batch") == batch_id]
    replies = _batch_replies(batch_id)
    if not row and not events and not replies:
        return f"No batch {batch_id} in the store or the log."
    sent = next((e for e in events if e.get("event") == "batched"), {})
    answered = next((e for e in events if e.get("event") == "answered"), {})
    when = lambda ts: datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%M UTC") if ts else "—"  # noqa: E731
    lines = [f"📦 {batch_id} · items {', '.join(map(str, row.get('items') or sent.get('items') or []))} · "
             f"{row.get('state') or 'from the log'}",
             f"composed {when(row.get('created_at') or next((e['at'] for e in events if e.get('event') == 'composed'), None))}"
             f" · sent {when(row.get('sent_at') or sent.get('at'))} to {sent.get('to') or row.get('conversation') or '—'}"
             f" · answered {when(row.get('replied_at') or row.get('answered_at') or answered.get('at'))}", "",
             row.get("text") or sent.get("text") or "(its text is not kept)"]
    reply = row.get("reply") or answered.get("text")
    if reply:
        lines += ["", "The primary's reply:", reply]
    relays = [e for e in events if e.get("event") in ("relayed", "noted", "asked-again", "unanswered", "unsent")]
    if relays:
        lines += ["", "What became of it:"] + [render_event(e) for e in relays]
    if replies:
        lines += ["", "Live Mail replies:"]
        for r in replies:
            bits = [f"item {r['item_id']}", str(r.get("reply_state") or "?"), f"answer {r.get('answer_kind') or '?'}"]
            if r.get("message_id") is not None:
                bits.append(f"M-{r['message_id']}" + (f" · {r['mail_state']}" if r.get("mail_state") else ""))
            lines.append(" · ".join(bits))
            if r.get("body"):
                lines += ["", str(r["body"])]
    return "\n".join(lines)


# @beacon[
#   id=oc-inbox-agent@publish,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=Publishes the day's inbox log page as record_kind log in Workflowy, an authored digest (render_digest: counts, every failure by name, the engine store path of the permanent record) — `📜 Inbox log · YYYY-MM-DD`, a child of the current inbox session's page, created once and rewritten after each batch, so Dan can read it in the Manager App's View. The permanent record is the engine store (engine_events + msg_messages); a pre-cutover log.jsonl is only ever read. A refused or failed publish raises with its reason (engine.seats.batch._settle lets it reach the keeper's heartbeat; the manual command exits 2), so the Workflowy copy never goes silently stale: the engine store stays the record.,
# ]
def publish(day: str | None = None, *, state_dir=None) -> str:
    from engine.store import FILE_NAME
    state = load(state_dir)
    holder = seats().holder(ROLE)
    page = holder.page if holder else None
    if not page:
        raise RuntimeError(f"not published: the inbox has no session page to publish under; {FILE_NAME} "
                           "(engine_events + msg_messages) stays the record")
    day = day or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    start = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()
    events = [e for e in read_log(state_dir, since=start)
              if (e.get("at") or 0) < start + 86400
              and not (e.get("journal") and (e.get("event") in RECORD_ONLY or _is_heartbeat(e)))]
    body = (f"*Written by `oc.sh inbox_agent log --publish` after each batch: the day's digest — what came in, what "
            f"went out, what failed. The permanent record lives in {FILE_NAME} (engine_events + msg_messages); "
            f"`oc.sh inbox_agent log --since 0 --all` reads it whole.*\n\n"
            + render_digest(day, events, state_dir=state_dir, open_now=len(open_items(state))) + "\n")
    from oc_common import Workflowy, note_json, find_yaml_key

    async def write() -> tuple[str | None, str | None]:
        handle = (((state.get("findings") or {}).get(PUBLISHED + day) or {}).get("pages") or {}).get(page)
        why = None
        async with Workflowy() as wf:
            if handle:
                reply_text = await wf.call("node", "edit", {"node_handle": handle, "note": body, "diff": "none"})
                j = note_json(reply_text)
                if not (j and j.get("success") is False):
                    return handle, None
                why = " ".join(str(j.get("error") or j.get("message") or "the edit was refused").split())[:200]
            reply_text = await wf.call("anchor", "point.capture", {"parent_handle": page, "name": f"📜 Inbox log · {day}",
                                                                  "content": body, "ap_id": "auto", "record_kind": "log"})
            j = note_json(reply_text)
            found = (find_yaml_key(j, "uuid") or find_yaml_key(j, "node_id") or find_yaml_key(j, "ap_id")) if j else None
            if isinstance(found, str) and re.fullmatch(r"[A-Z0-9]{4,8}", found):
                found = f"[ap:{found}]"
            if not (isinstance(found, str) and found):
                why = why or " ".join(str((j or {}).get("error") or "the capture returned no page").split())[:200]
                found = None
            return found, why

    handle, why = asyncio.run(asyncio.wait_for(write(), 60))
    if not handle:   # a refused or failed publish is never swallowed: the heartbeat carries it (batch._settle)
        raise RuntimeError(f"not published: {why or 'Workflowy refused'}; {FILE_NAME} "
                           "(engine_events + msg_messages) stays the record")
    with transaction(state_dir) as st:   # the day's page, remembered as the role's once-per-key memory (pruned with the findings)
        seen = st.setdefault("findings", {}).setdefault(PUBLISHED + day, {"at": time.time(), "state": "published",
                                                                         "pages": {}})
        seen.setdefault("pages", {})[page] = handle
    return handle


def prune(state: dict, now: float, *, store=None) -> None:
    """Settled items, finished batches and old findings older than KEEP_DAYS leave the role's queue (the journal keeps
    them): the queue's own rule (engine.seats.queue.prune), which the keeper's housekeeping runs too; the
    watches are the Switchboard's housekeeping. ``store`` is the one whose ``queue.edit`` holds ``state``: its reads
    keep a batch the Desk may still take."""
    from engine.seats import queue
    queue.prune(state, now - KEEP_DAYS * 86400, store=store)


# ----------------------------------------------------------------------------- the command

def _print_hold(result: dict) -> None:
    if result.get("logged"):
        print(f"{TOKEN}{result['n']} logged only, never sent (the delivery table: {result.get('why')}).")
        return
    due = result["due"]
    when = "now" if result["urgent"] else f"{hhmm(due)} UTC" if due else "?"
    where = ("at once, to the Desk first" if result.get("desk_first") else "straight to the primary") \
        if result["urgent"] else "held"
    print(f"{TOKEN}{result['n']} {where}: the batch goes out {when} (the engine's keeper sends it; nothing to arm).")
    if result.get("asked") and not result["urgent"]:
        print(f"   Not at once: the delivery table sends it in the batch ({result.get('why')}).")
    elif result["urgent"] and not result.get("asked"):
        how = "to the Desk first" if result.get("desk_first") else "straight through"
        print(f"   At once: the delivery table sends it {how} ({result.get('why')}).")


def watch_line(result: dict) -> str:
    """The one line a registration prints: the watch verb, `oc.sh quick` and a fork's program doorbell."""
    w = result.get("watch") or {}
    what = f"{w.get('program') or w.get('target')}" + (f" (Conductor {w.get('target')})" if w.get("program")
                                                       and w.get("target") else "")
    if not result.get("registered") or result.get("keeper") is False:
        return (f"🔔 the engine registered {what}, but {result.get('why') or 'its keeper is not running'}: the caller "
                "arms its own doorbell too")
    return (f"📥 The engine {'already watches' if result.get('already') else 'watches'} {what} for the Manager on "
            "duty: a change of state reaches it at once or in the inbox's batch, as the delivery table says; arm "
            "no doorbell of your own." + (f" Note: {result['why']}." if result.get("why") else ""))


def watching_line(target: str) -> str | None:
    """watch_line's already-watched form for a session or program the engine watches while its keeper runs (a fork's
    doorbell prints it), or None when nothing watches it: the caller never builds the registration's dict."""
    w = watching(target)
    return watch_line({"registered": True, "already": True, "watch": w, "keeper": True}) if w else None


def _watch_is_active(w: dict) -> bool:
    """Open watch that has not already finished/landed, or is claimed by a fork doorbell (matches oc_doorbells)."""
    if w.get("state") != "open":
        return False
    if w.get("claimed_by"):
        return True
    return w.get("kind") not in ("finished", "result")


def _format_watch_row(w: dict) -> str:
    return (f"  {'⏳' if w['state'] == 'open' else '🔔'} {w.get('program') or '-'} · "
            f"{w.get('target') or 'its Conductor not known yet'} · {w['state']}"
            + (" · nothing looks at it now" if w["state"] == "open" and not w.get("waiting") else "")
            + (f" · rang {hhmm(w['rang_at'])} UTC ({w.get('kind')}, {TOKEN}{w.get('last_item')})"
               if w.get("rang_at") else "")
            + (f" · by {w['by']}" if w.get("by") else "")
            + (f" · its stop goes to fork {w['claimed_by']}'s doorbell" if w.get("claimed_by") else ""))


def render_watches(report: dict, *, show_all: bool = False) -> str:
    from oc_common import cap_line
    keeper = report.get("keeper") or {}
    watches = list(report.get("watches") or [])
    active = [w for w in watches if _watch_is_active(w)]
    idle_open = [w for w in watches if w.get("state") == "open" and not _watch_is_active(w)]
    rang = [w for w in watches if w.get("state") != "open"]
    counts = (f" · {len(active)} active, {len(idle_open)} idle-open, {len(rang)} rang" if watches else "")
    lines = [f"Keeper: {'live' if keeper.get('live') else 'down'} · {keeper.get('why') or ''}"
             + (f" · pid {keeper['pid']}" if keeper.get("pid") else "")
             + counts]
    if not watches:
        lines.append("  no program watched")
        return "\n".join(lines)
    active_sorted = sorted(active, key=lambda w: (not bool(w.get("claimed_by")), bool(w.get("rang_at")),
                                                  -(w.get("rang_at") or w.get("added_at") or 0)))
    if show_all:
        for w in (*active_sorted, *idle_open, *rang):
            lines.append(_format_watch_row(w))
    else:
        for w in active_sorted:
            lines.append(_format_watch_row(w))
        omitted = len(idle_open) + len(rang)
        if cap := cap_line(omitted, flag="--all",
                           noun="rang/finished watch" if omitted == 1 else "rang/finished watches"):
            lines.append("  " + cap)
    return "\n".join(lines)


def main(argv=None) -> int:
    from oc_common import prose_flag
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    parser = argparse.ArgumentParser(prog="oc.sh inbox_agent", description=__doc__.split("\n\n")[0])
    verbs = parser.add_subparsers(dest="verb", required=True)
    shown = verbs.add_parser("status", help="who covers: covering · starting · overdue · stopped (exit 0·3·4·5)")
    shown.add_argument("--json", action="store_true")
    shown.add_argument("--no-host", action="store_true", help="skip the session's liveness check")
    starts = verbs.add_parser("start", help="hand the inbox over to a new holder (oc.sh standing hand-over inbox)")
    starts.add_argument("--page", help="an existing session page (default: a new page from the inbox's template)")
    starts.add_argument("--model", help="override the inbox ladder with grok · kimi · gpt")
    starts.add_argument("--agent", help="override the inbox ladder and --model with a named quick agent")
    starts.add_argument("--successor-of", help="the covering inbox agent handing over")
    stops = verbs.add_parser("stop", help="stand the inbox down (oc.sh standing stop inbox; never ends a process)")
    stops.add_argument("--session", required=True)
    beats = verbs.add_parser("beat", help="whether this session holds the inbox (it adopts no one)")
    beats.add_argument("--session")
    holds = verbs.add_parser("hold", help="item N into the next batch to the primary")
    holds.add_argument("n", type=int)
    prose_flag(holds, "--text", required=True, help="one or two lines: what it asks, for the primary")
    prose_flag(holds, "--recommends", help="what the sender recommends, if it said")
    holds.add_argument("--urgent", action="store_true", help="straight to the primary, now (what the delivery table "
                                                             "sends at once, read from a message's own words)")
    holds.add_argument("--session")
    finds = verbs.add_parser("finding", help="a check-in finding into the next batch, once per KEY")
    finds.add_argument("key", help="the problem's identity, e.g. '[ap:P] -003 stuck since 13:50'")
    prose_flag(finds, "--text", required=True,
               help="one or two lines for the primary: what, since when, what you checked")
    finds.add_argument("--program", help="the program it concerns, [ap:P]")
    prose_flag(finds, "--recommends", help="the act you think is needed (the primary acts)")
    finds.add_argument("--urgent", action="store_true", help="straight to the primary (the urgent rules only)")
    finds.add_argument("--again", action="store_true", help="hold a KEY already reported once more, as a reminder")
    finds.add_argument("--known", action="store_true", help="record KEY as known (the baseline): never batched")
    finds.add_argument("--session")
    dones = verbs.add_parser("done", help="item N settled: no reply, no batch")
    dones.add_argument("n", type=int)
    prose_flag(dones, "--note")
    dones.add_argument("--session")
    for verb, says in (("reply", "the inbox's own bookkeeping answer to item N's sender"),
                       ("rule", "its own ruling on item N under Dan's standing permission [ap:9YT8P2] (the halt bar)")):
        replies = verbs.add_parser(verb, help=says)
        replies.add_argument("n", type=int)
        prose_flag(replies, "--text", required=True, file_flags=("--text-file", "--file"), strip=False)
        replies.add_argument("--session")
    dismiss_p = verbs.add_parser("dismiss", help="dismiss item N with a reason (clears retention)")
    dismiss_p.add_argument("n", type=int)
    prose_flag(dismiss_p, "--reason", required=True, file_flags=("--reason-file",))
    dismiss_p.add_argument("--session")
    requeue_p = verbs.add_parser("requeue", help="return item N to held with unanswered_asked=0 and cleared_at=None")
    requeue_p.add_argument("n", type=int)
    requeue_p.add_argument("--session")
    show_p = verbs.add_parser("show", help="print item N's full text and state")
    show_p.add_argument("n", type=int)
    show_p.add_argument("--json", action="store_true")
    ticks = verbs.add_parser("tick", help="a by-hand pass of the batch duty (the keeper runs it every pass)")
    ticks.add_argument("--now", action="store_true", help="compose what waits now, as urgent")
    watches_p = verbs.add_parser("watch", help="register one program or session with the engine's watches (for the "
                                               "Manager on duty): it rings only on a change of state")
    watches_p.add_argument("handle", help="a program root [ap:PROG] (its current Conductor) or a session id")
    watches_p.add_argument("--program", help="with a session id: the program it is the Conductor of")
    watches_p.add_argument("--by", help="who registers it (default: the caller)")
    unwatches = verbs.add_parser("unwatch", help="stop watching one program or session")
    unwatches.add_argument("handle")
    lists = verbs.add_parser("watches", help="the engine's keeper and active watched programs (--all for rang/finished)")
    lists.add_argument("--all", action="store_true", help="include rang and already-finished watches")
    lists.add_argument("--json", action="store_true")
    logs = verbs.add_parser("log", help="recent inbox and watch history (default: last 6h, newest 50 events)")
    logs.add_argument("--since", default=DEFAULT_LOG_SINCE,
                      help=f"how far back (default {DEFAULT_LOG_SINCE}; 0 or all = everything)")
    logs.add_argument("--limit", type=int, default=None,
                      help=f"max events to print (default {DEFAULT_LOG_LIMIT} in text mode; 0 or --all = every event)")
    logs.add_argument("--all", action="store_true",
                      help="show every event in the --since window without the default row cap")
    logs.add_argument("-v", "--verbose", action="store_true",
                      help="include low-level engine journal lines (seat.started/ended, steer.arrived, seat.waiting, "
                           "leg.changed, action.done, context_watchdog) for watch debugging")
    logs.add_argument("--json", action="store_true",
                      help="emit JSON array of events in the window (uncapped unless --limit is given)")
    logs.add_argument("--publish", action="store_true",
                      help="also publish today's digest page into Workflowy (a refusal is printed and exits 2)")
    logs.add_argument("--batch", help="print one batch whole (B0141): its text, sent, answered, its relays")
    verbs.add_parser("queue", help="the open items: what the next batch carries")
    args = parser.parse_args(argv)
    try:
        if args.verb == "status":
            report = status(check_host=not args.no_host)
            if args.json:
                print(json.dumps({**report, **{k: iso(report[k]) for k in (
                    "started_at", "stopped_at", "last_wake_at", "next_wake_at", "due_at")}}, indent=1, ensure_ascii=False))
            else:
                print("Inbox: " + line(report))
            return EXIT.get(report["status"], 5)
        if args.verb == "start":
            agent = args.agent
            if args.model is not None:
                agent, warning = agent_for(args.model, agent)
                if warning:
                    print(f"⚠️  {warning}", file=sys.stderr)
            report = start(args.page, successor_of=args.successor_of, agent=agent)
            print("Inbox: " + line(report))
            return 0
        if args.verb == "stop":
            report = stop(args.session)
            print(f"Inbox: {args.session} stood down · now {line(report)}")
            return 0
        if args.verb == "beat":
            session = _session_of(args.session)
            if not session:
                raise ValueError("--session: which inbox session is beating")
            report, warning = beat(session)
            if warning:
                print(f"⚠️  {warning}", file=sys.stderr)
            print("Inbox: " + line(report))
            return 0
        if args.verb == "hold":
            result = hold(args.n, args.text,
                          recommends=args.recommends, urgent=args.urgent,
                          session=args.session)
            _print_hold(result)
            return 0
        if args.verb == "finding":
            result = finding(args.key, args.text, program=args.program,
                             recommends=args.recommends, urgent=args.urgent,
                             again=args.again, known=args.known, session=args.session)
            if result.get("held"):
                _print_hold(result)
            elif result.get("known"):
                print(f"Known: {result['key']} (the baseline): never batched.")
            else:
                seen = result["seen"]
                said = {"known": "known", "rung": "rung by the doorbell"}.get(seen.get("state"), "reported")
                print(f"Already {said} since {hhmm(seen['at'])} "
                      f"UTC{' (' + TOKEN + str(seen['n']) + ')' if seen.get('n') else ''}: not held again "
                      "(--again holds a reminder).")
            return 0
        if args.verb == "done":
            done(args.n, args.note, session=args.session)
            print(f"{TOKEN}{args.n} settled: no reply, no batch.")
            return 0
        if args.verb in ("reply", "rule"):
            rules = args.verb == "rule"
            rc = reply(args.n, args.text, rules=rules, session=args.session)
            print(f"{TOKEN}{args.n} {'ruled' if rules else 'answered'} by the inbox." if rc == 0 else
                  f"{TOKEN}{args.n}: the {'ruling' if rules else 'reply'} was not sent (exit {rc}); the item stays "
                  "open.")
            return rc
        if args.verb == "dismiss":
            item = dismiss(args.n, args.reason, session=args.session)
            print(f"{TOKEN}{args.n} dismissed · {item.get('dismissed_reason')}")
            return 0
        if args.verb == "requeue":
            requeue(args.n, session=args.session)
            print(f"{TOKEN}{args.n} held again · unanswered_asked=0")
            return 0
        if args.verb == "show":
            item = show(args.n)
            if args.json:
                print(json.dumps(item, indent=1, ensure_ascii=False, default=str))
            else:
                print(f"{TOKEN}{args.n} · {item.get('state') or 'unknown'}"
                      f" · asked {item.get('asked', 0)} · unanswered {item.get('unanswered_asked', 0)}")
                if item.get("sender"):
                    print(f"sender: {item['sender']} · reply: {item.get('reply') or '—'}")
                if item.get("dismissed_reason"):
                    print(f"dismissed: {item['dismissed_reason']}")
                if item.get("text"):
                    print("")
                    print(item["text"])
            return 0
        if args.verb == "tick":
            s = seats()                    # the Store transaction() opens the queue edit on, passed along to prune
            with transaction() as state:
                prune(state, time.time(), store=s.store)
            rc = tick(now_flag=args.now)
            return rc
        if args.verb == "watch":
            from oc_managers import caller_identity
            by = args.by
            if not by:
                with contextlib.suppress(Exception):
                    by = caller_identity().get("label")
            result = watch(args.handle, program=args.program, by=by,
                           conductor=True if args.program and _is_session(args.handle) else None)
            print(watch_line(result))
            return 0 if result["registered"] else 3
        if args.verb == "unwatch":
            entry = unwatch(args.handle)
            print(f"🔕 no longer watching {entry.get('program') or entry.get('target')}: the engine stops looking at it.")
            return 0
        if args.verb == "watches":
            report = watch_report()
            print(json.dumps(report, indent=1, ensure_ascii=False) if args.json
                  else render_watches(report, show_all=args.all))
            return 0
        if args.verb == "log":
            if args.batch:
                print(render_batch(args.batch))
                return 0
            if args.limit is not None and args.limit < 0:
                raise ValueError(f"--limit must be >= 0 (got {args.limit})")
            since = None if str(args.since).strip() in ("0", "all") else since_of(args.since)
            events = _log_events(read_log(since=since), verbose=args.verbose)
            if args.json:
                from oc_common import cap_list
                limit = None if (args.all or args.limit in (None, 0)) else args.limit
                if limit is not None:
                    events, _ = cap_list(events, limit, tail=True)
                print(json.dumps(events, separators=(",", ":"), ensure_ascii=False))
            else:
                limit = None if (args.all or args.limit == 0) else (
                    DEFAULT_LOG_LIMIT if args.limit is None else args.limit)
                if not events and since is not None:
                    print(f"(no inbox history in the last {args.since} · try --since 24h or --since 0)")
                else:
                    print(render_log(events, limit=limit, verbose=args.verbose))
            if args.publish:
                print(f"published: {publish()}")   # a refusal raises: the handler below prints it and exits 2
            return 0
        state = load()
        items = open_items(state)
        held = sorted((i for i in (state.get("items") or {}).values() if i.get("state") in FOR_CALL),
                      key=lambda i: i["n"])
        if not items and not held:
            print("No open items.")
            return 0
        due = due_at(state)
        if items:
            print(f"Open items (next batch {hhmm(due) + ' UTC' if due else 'not due'}):")
        for item in items:
            print(f"  {TOKEN}{item['n']} {item['state']:7} {hhmm(item['at'])} · {item.get('sender')} · "
                  f"{(item.get('summary') or ' '.join(str(item.get('text') or '').split()))[:120]}")
        if held:   # a fork's doorbell brings these; each returns to the batch by itself if it cannot
            print("Held for a fork's doorbell (settled on its receipt, else back to the batch):")
        for item in held:
            who = (item.get("claim") or item.get("delivery") or {}).get("fork") or "?"
            print(f"  {TOKEN}{item['n']} {item['state']} · fork {who} · "
                  f"{' '.join(str(item.get('summary') or '').split())[:120]}")
        return 0
    except Retired as refused:   # §14.3: a retired holder's verb changes nothing
        print(str(refused))
        return 6
    except (ValueError, RuntimeError) as exc:
        print(f"oc.sh inbox_agent {args.verb}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
